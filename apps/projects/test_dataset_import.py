import csv
import io
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from .dataset_import_service import IMPORT_POLICY, DatasetImportError, FormDatasetImporter, definition_hash, read_dataset
from .models import FormData, FormDataImportBatch, FormDefinition, Project, ProjectMember


class DatasetFileTests(SimpleTestCase):
    def test_csv_preserves_duplicate_headers_and_identifiers(self):
        result = read_dataset(SimpleUploadedFile("kobo.csv", b'\xef\xbb\xbffarm_id,name,farm_id\n0012,Example,F012\n'))
        self.assertEqual(result["headers"], ["farm_id", "name", "farm_id"])
        self.assertEqual(result["rows"][0]["values"], ["0012", "Example", "F012"])

    def test_semicolon_csv_and_blank_cells(self):
        result = read_dataset(SimpleUploadedFile("farm.csv", b'code;count;remarks\nF01;2;\n'))
        self.assertEqual(result["rows"][0]["values"], ["F01", "2", ""])

    def test_excel_data_sheet_and_formula_rejection(self):
        book = Workbook()
        book.active.title = "Notes"
        sheet = book.create_sheet("Data")
        sheet.append(["farm_code", "count"])
        sheet.append(["F01", 3])
        output = io.BytesIO()
        book.save(output)
        self.assertEqual(read_dataset(SimpleUploadedFile("farm.xlsx", output.getvalue()))["rows"][0]["values"], ["F01", "3"])
        sheet["B2"] = "=1+2"
        output = io.BytesIO()
        book.save(output)
        with self.assertRaisesMessage(DatasetImportError, "formulas"):
            read_dataset(SimpleUploadedFile("farm.xlsx", output.getvalue()))

    def test_invalid_files_and_misaligned_rows(self):
        for name, content in [("file.xls", b"bad"), ("file.xlsx", b"bad"), ("file.csv", b"a,b\n1,2,3\n"), ("file.csv", b"a,,b\n1,2,3\n")]:
            with self.subTest(name=name, content=content):
                with self.assertRaises(DatasetImportError):
                    read_dataset(SimpleUploadedFile(name, content))

    def test_limits_are_enforced(self):
        with patch("apps.projects.dataset_import_service.MAX_ROWS", 1):
            with self.assertRaises(DatasetImportError):
                read_dataset(SimpleUploadedFile("x.csv", b"a\n1\n2\n"))
        with patch("apps.projects.dataset_import_service.MAX_BYTES", 2):
            with self.assertRaises(DatasetImportError):
                read_dataset(SimpleUploadedFile("x.csv", b"a\n1\n"))

    def test_header_suggestions_do_not_guess_duplicate_matches(self):
        form = SimpleNamespace(form_defn=json.dumps({"pages": [{"fields": [{"count_cattle": {"name": "count_cattle", "type": "integer"}}]}]}))
        importer = FormDatasetImporter(form, None)
        self.assertEqual(importer.suggest_mapping(["ncattle2"])["count_cattle"], 0)
        self.assertNotIn("_source_id", importer.suggest_mapping(["_source_id", "_source_id"]))


@override_settings(DEBUG=True)
class DatasetImportFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("import-admin", "import@example.invalid", None)
        self.other = get_user_model().objects.create_user("other-importer")
        self.project = Project.objects.create(title="Import tests", access="private")
        self.fields = [
            {"name": "farm_code", "type": "text", "required": "yes"},
            {"name": "count", "type": "integer", "required": "yes", "constraint": ". >= 0"},
            {"name": "remarks", "type": "text"},
            {"name": "district", "type": "select_one", "options": [{"name": "D01", "label": "Morogoro MC"}, {"name": "D02", "label": "Other district"}]},
            {"name": "ward", "type": "select_one", "choice_filter": "parent = ${district}", "options": [{"name": "W01", "label": "Shared ward", "parent": "D01"}, {"name": "W02", "label": "Shared ward", "parent": "D02"}]},
            {"name": "double_count", "type": "calculate", "calculation": "${count} * 2"},
        ]
        self.form = FormDefinition.objects.create(project=self.project, title="Farm", code=11, active=1, is_root=True, form_defn=self.definition(self.fields))
        self.importer = FormDatasetImporter(self.form, self.user)
        self.client.force_login(self.user)

    def definition(self, fields):
        return json.dumps({"pages": [{"fields": [{field["name"]: field} for field in fields]}]})

    def configuration(self, mapping, mode="create", match="uuid"):
        return {"mode": mode, "match_field": match, "date_format": "%Y-%m-%d", "missing_na": True, "mapping": mapping, "confirmation_token": "verified", "import_policy": IMPORT_POLICY}

    def batch(self, rows, configuration):
        width = max(len(row) for row in rows)
        return FormDataImportBatch.objects.create(form=self.form, user=self.user, filename="test.csv", definition_hash=definition_hash(self.form), status="previewed", configuration=configuration, dataset={"headers": [f"column{i}" for i in range(width)], "rows": [{"number": i + 2, "values": row} for i, row in enumerate(rows)]})

    def create_record(self, code="F01", count="2", remarks="Original"):
        batch = self.batch([[code, count, remarks]], self.configuration({"farm_code": 0, "count": 1, "remarks": 2}))
        self.importer.commit(batch.pk, "verified")
        return FormData.objects.filter(form=self.form, form_data__farm_code=code).latest("pk")

    def test_create_calculate_and_idempotent_confirm(self):
        batch = self.batch([["F01", "3", "SRC01"]], self.configuration({"farm_code": 0, "count": 1, "_source_id": 2}))
        completed = self.importer.commit(batch.pk, "verified")
        record = FormData.objects.get(form=self.form)
        self.assertEqual(record.form_data["double_count"], 6)
        self.assertEqual(record.created_by, self.user)
        self.assertEqual(completed.source_records, {"SRC01": record.uuid})
        self.assertEqual(completed.dataset, {})
        self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.count(), 1)

    def test_update_retains_unmapped_values_and_records_editor(self):
        record = self.create_record()
        original_uuid = record.uuid
        FormData.objects.filter(pk=record.pk).update(form_data={**record.form_data, "legacy_metadata": "retain"})
        batch = self.batch([["F01", "5"]], self.configuration({"_match_key": 0, "count": 1}, "update", "farm_code"))
        result = self.importer.commit(batch.pk, "verified")
        record.refresh_from_db()
        self.assertEqual((result.created_count, result.updated_count), (0, 1))
        self.assertEqual(record.uuid, original_uuid)
        self.assertEqual(record.form_data["remarks"], "Original")
        self.assertEqual(record.form_data["legacy_metadata"], "retain")
        self.assertEqual(record.form_data["count"], 5)
        self.assertEqual(record.form_data["double_count"], 10)
        self.assertEqual(record.updated_by, self.user)

    def test_upsert_updates_and_creates(self):
        self.create_record()
        batch = self.batch([["F01", "4"], ["F02", "7"]], self.configuration({"farm_code": 0, "count": 1}, "upsert", "farm_code"))
        result = self.importer.commit(batch.pk, "verified")
        self.assertEqual((result.created_count, result.updated_count), (1, 1))
        self.assertEqual(FormData.objects.count(), 2)

    def test_form_constraint_does_not_block_import(self):
        batch = self.batch([["F01", "4"], ["F02", "-1"]], self.configuration({"farm_code": 0, "count": 1}))
        result = self.importer.commit(batch.pk, "verified")
        self.assertEqual(result.created_count, 2)
        self.assertEqual(FormData.objects.get(form_data__farm_code="F02").form_data["count"], -1)
        batch.refresh_from_db()
        self.assertEqual(batch.status, "imported")

    def test_late_failure_rolls_back_earlier_rows(self):
        batch = self.batch([["F01", "4"], ["F02", "5"]], self.configuration({"farm_code": 0, "count": 1}))
        original = self.importer.save_submission
        calls = []
        def save(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise DatasetImportError("Simulated later failure")
            return original(*args, **kwargs)
        with patch.object(self.importer, "save_submission", side_effect=save):
            with self.assertRaises(DatasetImportError):
                self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.count(), 0)

    def test_choice_labels_resolve_using_parent_filter(self):
        batch = self.batch([["F01", "1", "Morogoro MC", "Shared ward"]], self.configuration({"farm_code": 0, "count": 1, "district": 2, "ward": 3}))
        self.importer.commit(batch.pk, "verified")
        record = FormData.objects.get(form=self.form)
        self.assertEqual(record.form_data["district"], "D01")
        self.assertEqual(record.form_data["ward"], "W01")

    def test_duplicate_keys_and_ambiguous_existing_matches_are_rejected(self):
        configuration = self.configuration({"farm_code": 0, "count": 1}, "upsert", "farm_code")
        batch = self.batch([["F01", "1"], ["F01", "2"]], configuration)
        with self.assertRaises(DatasetImportError):
            self.importer.commit(batch.pk, "verified")
        self.create_record()
        self.create_record()
        batch = self.batch([["F01", "3"]], configuration)
        with self.assertRaises(DatasetImportError):
            self.importer.commit(batch.pk, "verified")

    def test_schema_change_and_stale_confirmation_are_rejected(self):
        batch = self.batch([["F01", "1"]], self.configuration({"farm_code": 0, "count": 1}))
        with self.assertRaises(DatasetImportError):
            self.importer.commit(batch.pk, "old-token")
        FormDefinition.objects.filter(pk=self.form.pk).update(form_defn=self.definition(self.fields + [{"name": "new", "type": "text"}]))
        with self.assertRaisesMessage(DatasetImportError, "definition changed"):
            self.importer.commit(batch.pk, "verified")

    def test_source_id_cannot_target_two_records(self):
        self.create_record("F01")
        self.create_record("F02")
        configuration = self.configuration({"farm_code": 0, "count": 1, "_source_id": 2}, "update", "farm_code")
        batch = self.batch([["F01", "3", "SAME"], ["F02", "4", "SAME"]], configuration)
        with self.assertRaisesMessage(DatasetImportError, "Duplicate source identifier"):
            self.importer.commit(batch.pk, "verified")
        self.assertEqual(list(FormData.objects.values_list("form_data__count", flat=True)), [2, 2])

    def test_changed_definition_upload_can_be_discarded(self):
        batch = self.batch([["F01", "1"]], self.configuration({"farm_code": 0, "count": 1}))
        FormDefinition.objects.filter(pk=self.form.pk).update(form_defn=self.definition(self.fields + [{"name": "new", "type": "text"}]))
        response = self.client.post(reverse("projects:form-data-import-batch", kwargs={"pk": self.form.pk, "batch_id": batch.pk}), {"action": "discard"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(FormDataImportBatch.objects.filter(pk=batch.pk).exists())

    def test_parent_source_id_is_resolved_and_relationship_enforced(self):
        parent_batch = self.batch([["F01", "1", "EXTERNAL01"]], self.configuration({"farm_code": 0, "count": 1, "_source_id": 2}))
        self.importer.commit(parent_batch.pk, "verified")
        self.form.children = "12"
        self.form.save()
        child = FormDefinition.objects.create(project=self.project, title="Animal", code=12, form_role="CHILD", active=1, form_defn=self.definition([{"name": "animal_id", "type": "text", "required": "yes"}]))
        importer = FormDatasetImporter(child, self.user)
        dataset = {"headers": ["parent", "animal"], "rows": [{"number": 2, "values": ["EXTERNAL01", "A01"]}]}
        configuration = self.configuration({"_parent_id": 0, "animal_id": 1})
        batch = FormDataImportBatch.objects.create(form=child, user=self.user, filename="animals.csv", definition_hash=definition_hash(child), dataset=dataset, configuration=configuration, status="previewed")
        importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.get(form=child).parent_id, FormData.objects.get(form=self.form).uuid)

    def test_templates_have_schema_headers_and_no_calculated_inputs(self):
        response = self.client.get(reverse("projects:form-data-template", args=[self.form.pk]), {"format": "xlsx"})
        self.assertEqual(response.status_code, 200)
        book = load_workbook(io.BytesIO(response.content), read_only=True)
        headers = list(next(book["Data"].iter_rows(values_only=True)))
        self.assertIn("farm_code", headers)
        self.assertNotIn("double_count", headers)
        self.assertIn("Choices", book.sheetnames)
        book.close()

    def test_templates_only_include_basic_identifiers_and_relevant_parent_column(self):
        root_headers = next(csv.reader(io.StringIO(self.importer.template("csv").decode("utf-8-sig"))))
        self.assertEqual(root_headers[0], "_uuid")
        self.assertNotIn("_parent_id", root_headers)
        self.assertNotIn("_source_id", root_headers)
        self.assertNotIn("_match_key", root_headers)
        child, _ = self.child_fixture()
        importer = FormDatasetImporter(child, self.user)
        headers = next(csv.reader(io.StringIO(importer.template("csv").decode("utf-8-sig"))))
        self.assertEqual(headers, ["_uuid", "_parent_id", "animal_id"])

    def test_excel_template_has_styles_field_guide_and_nonblocking_choice_dropdowns(self):
        book = load_workbook(io.BytesIO(self.importer.template("xlsx")))
        data = book["Data"]
        self.assertEqual(book.sheetnames, ["Data", "Fields", "Choices", "Import Notes"])
        self.assertEqual(data.freeze_panes, "B2")
        self.assertFalse(data.sheet_view.showGridLines)
        self.assertEqual(data["A1"].fill.fgColor.rgb, "000F766E")
        self.assertEqual(data["A2"].number_format, "@")
        self.assertEqual(data.max_row, 2)
        self.assertTrue(all(cell.value is None for cell in data[2]))
        for sheet in book:
            for row in sheet:
                for cell in row:
                    for side in (cell.border.left, cell.border.right, cell.border.top, cell.border.bottom):
                        self.assertEqual(side.style, "thin")
                        self.assertEqual(side.color.rgb, "00CBD5E1")
        guides = {row[0]: row for row in book["Fields"].iter_rows(min_row=2, values_only=True)}
        self.assertEqual(guides["_source_id"][-1], "No")
        self.assertIn("Advanced", guides["_match_key"][4])
        self.assertEqual(guides["double_count"][-1], "No")
        self.assertIn("Calculated", guides["double_count"][4])
        dropdowns = list(data.data_validations.dataValidation)
        self.assertEqual(len(dropdowns), 2)
        for dropdown in dropdowns:
            self.assertFalse(dropdown.showErrorMessage)
            self.assertTrue(dropdown.allow_blank)
            self.assertIn(dropdown.formula1.lstrip("="), book.defined_names)
        book.close()

    def test_customized_root_template_can_be_filled_previewed_and_imported(self):
        book = load_workbook(io.BytesIO(self.importer.template("xlsx")))
        headers = [cell.value for cell in book["Data"][1]]
        identifier = str(uuid.uuid4())
        values = {"_uuid": identifier, "farm_code": "00017", "count": 3, "district": "D01", "ward": "W01"}
        for key, value in values.items():
            book["Data"].cell(row=2, column=headers.index(key) + 1, value=value)
        content = io.BytesIO()
        book.save(content)
        book.close()
        dataset = read_dataset(SimpleUploadedFile("filled.xlsx", content.getvalue()))
        configuration = self.configuration(self.importer.suggest_mapping(dataset["headers"]))
        prepared, errors = self.importer.review(dataset, configuration)
        self.assertEqual(errors, [])
        self.assertEqual(prepared[0]["data"]["farm_code"], "00017")
        self.assertIsNone(prepared[0]["parent"])
        batch = FormDataImportBatch.objects.create(form=self.form, user=self.user, filename="filled.xlsx", definition_hash=definition_hash(self.form), dataset=dataset, configuration=configuration, status="previewed")
        self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.get(uuid=identifier).form_data["double_count"], 6)

    def test_child_template_roundtrip_maps_each_parent_uuid(self):
        child, parent = self.child_fixture()
        other = self.create_record("PARENT02")
        importer = FormDatasetImporter(child, self.user)
        book = load_workbook(io.BytesIO(importer.template("xlsx")))
        book["Data"].append([str(uuid.uuid4()), parent.uuid, "A01"])
        book["Data"].append([str(uuid.uuid4()), other.uuid, "A02"])
        content = io.BytesIO()
        book.save(content)
        book.close()
        dataset = read_dataset(SimpleUploadedFile("children.xlsx", content.getvalue()))
        prepared, errors = importer.review(dataset, self.configuration(importer.suggest_mapping(dataset["headers"])))
        self.assertEqual(errors, [])
        self.assertEqual([row["parent"].uuid for row in prepared], [parent.uuid, other.uuid])

    def test_upload_map_preview_confirm_endpoints(self):
        url = reverse("projects:form-data-import", args=[self.form.pk])
        response = self.client.post(url, {"dataset": SimpleUploadedFile("farm.csv", b"code,count\nF01,3\n")})
        self.assertEqual(response.status_code, 302)
        batch_url = response.url
        response = self.client.post(batch_url, {"action": "preview", "mode": "create", "match_field": "uuid", "date_format": "%Y-%m-%d", "map_farm_code": "0", "map_count": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Import 1 row")
        self.assertEqual(FormData.objects.count(), 0)
        batch = FormDataImportBatch.objects.get()
        response = self.client.post(batch_url, {"action": "confirm", "confirmation_token": batch.configuration["confirmation_token"]})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FormData.objects.count(), 1)

    def test_private_batches_and_write_permissions(self):
        batch = self.batch([["F01", "1"]], self.configuration({"farm_code": 0, "count": 1}))
        ProjectMember.objects.create(project=self.project, member=self.other, active=True)
        self.other.user_permissions.add(Permission.objects.get(codename="add_formdata", content_type__app_label="projects"))
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("projects:form-data-import-batch", args=[self.form.pk, batch.pk])).status_code, 404)
        url = reverse("projects:form-data-import", args=[self.form.pk])
        response = self.client.post(url, {"dataset": SimpleUploadedFile("farm.csv", b"code,count\nF01,1\n")})
        self.assertEqual(response.status_code, 302)
        response = self.client.post(response.url, {"action": "preview", "mode": "update", "match_field": "farm_code", "date_format": "%Y-%m-%d", "map_farm_code": "0", "map_count": "1"})
        self.assertEqual(response.status_code, 403)

    def test_import_ui_shows_preview_and_all_mapping_rows(self):
        response = self.client.get(reverse("projects:form-data-import", args=[self.form.pk]))
        self.assertContains(response, "Dataset preview")
        self.assertContains(response, "Column mapping")
        self.assertContains(response, "Download Excel template")
        self.assertNotContains(response, "di-progress")
        self.assertNotContains(response, "showField(")
        self.assertNotContains(response, "Identifiers &amp; relationships")
        self.assertNotContains(response, "Unmapped only")
        self.assertContains(response, 'name="map__uuid"')
        self.assertContains(response, 'name="map__source_id"')
        self.assertContains(response, 'name="map__parent_id"')
        self.assertContains(response, 'class="di-file-picker"')
        self.assertContains(response, 'for="dataset" class="di-button"')
        self.assertContains(response, 'class="di-advanced-options"')
        basic_names = {field["name"] for field in response.context["basic_mapping_rows"]}
        self.assertTrue({"_uuid", "_parent_id"}.issubset(basic_names))
        self.assertFalse({"_source_id", "_match_key"} & basic_names)
        self.assertEqual({field["name"] for field in response.context["advanced_mapping_rows"]}, {"_source_id", "_match_key"})
        content = response.content.decode()
        advanced = content.split('<details class="di-advanced-options">', 1)[1].split('</details>', 1)[0]
        self.assertIn('name="map__source_id"', advanced)
        self.assertIn('name="map__match_key"', advanced)
        self.assertNotIn('name="map__uuid"', advanced)
        self.assertNotIn('name="map__parent_id"', advanced)
        batch = self.batch([["F01", "3"]], self.configuration({"farm_code": 0, "count": 1}))
        response = self.client.get(reverse("projects:form-data-import-batch", args=[self.form.pk, batch.pk]))
        self.assertEqual(response.context["mapping_ui"]["mapping"]["farm_code"], "0")
        self.assertEqual(response.context["columns"][0]["sample"], "F01")
        self.assertContains(response, "Source sample")
        self.assertContains(response, "Dataset preview")
        self.assertContains(response, "Preview import")
        self.assertNotContains(response, "Validate &amp; preview")
        self.assertEqual(response.context["mapping_ui"]["datasetRows"], batch.dataset["rows"])
        self.assertEqual(len(response.context["mapping_rows"]), len(self.importer.targets))
        self.assertNotContains(response, "Import settings")

    def test_missing_required_and_invalid_types_import_as_supplied(self):
        batch = self.batch([["not-a-number"]], self.configuration({"count": 0}))
        prepared, errors = self.importer.review(batch.dataset, batch.configuration)
        self.assertEqual(errors, [])
        self.assertIn("count", prepared[0]["notices"])
        self.assertEqual(FormData.objects.count(), 0)
        with patch.object(self.importer.service, "_clean_submission_payload", side_effect=AssertionError("Must not validate")):
            self.importer.commit(batch.pk, "verified")
        record = FormData.objects.get()
        self.assertNotIn("farm_code", record.form_data)
        self.assertEqual(record.form_data["count"], "not-a-number")

    def test_choice_filter_and_relevance_do_not_reject_or_clear_values(self):
        self.fields.append({"name": "hidden_answer", "type": "text", "relevant": "${count} > 100"})
        self.form.form_defn = self.definition(self.fields)
        self.form.save(update_fields=["form_defn"])
        importer = FormDatasetImporter(self.form, self.user)
        batch = self.batch([["F01", "1", "D01", "W02", "keep me"]], self.configuration({"farm_code": 0, "count": 1, "district": 2, "ward": 3, "hidden_answer": 4}))
        importer.commit(batch.pk, "verified")
        record = FormData.objects.get()
        self.assertEqual(record.form_data["ward"], "W02")
        self.assertEqual(record.form_data["hidden_answer"], "keep me")

    def test_unknown_choices_and_invalid_dates_are_nonblocking_notices(self):
        self.fields.append({"name": "sample_date", "type": "date"})
        self.form.form_defn = self.definition(self.fields)
        self.form.save(update_fields=["form_defn"])
        importer = FormDatasetImporter(self.form, self.user)
        batch = self.batch([["unknown", "yesterday-ish"]], self.configuration({"district": 0, "sample_date": 1}))
        prepared, errors = importer.review(batch.dataset, batch.configuration)
        self.assertEqual(errors, [])
        self.assertTrue({"district", "sample_date"}.issubset(prepared[0]["notices"]))
        importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.get().form_data["sample_date"], "yesterday-ish")

    def test_broken_calculation_retains_existing_value(self):
        record = self.create_record()
        self.fields[-1]["calculation"] = "unsupported-function(${count})"
        self.form.form_defn = self.definition(self.fields)
        self.form.save(update_fields=["form_defn"])
        importer = FormDatasetImporter(self.form, self.user)
        batch = self.batch([["F01", "7"]], self.configuration({"farm_code": 0, "count": 1}, "update", "farm_code"))
        prepared, errors = importer.review(batch.dataset, batch.configuration)
        self.assertEqual(errors, [])
        self.assertIn("double_count", prepared[0]["notices"])
        importer.commit(batch.pk, "verified")
        record.refresh_from_db()
        self.assertEqual(record.form_data["double_count"], 4)
        self.assertEqual(record.form_data["count"], 7)

    def test_old_validation_preview_must_be_previewed_again(self):
        batch = self.batch([["F01", "1"]], self.configuration({"farm_code": 0, "count": 1}))
        batch.status = "validated"
        batch.save(update_fields=["status"])
        with self.assertRaisesMessage(DatasetImportError, "Preview this upload again"):
            self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.count(), 0)

    def test_paged_source_preview_includes_all_rows_and_columns(self):
        rows = [[f"F{i:02}", str(i), "unmapped data", "<script>alert(1)</script>"] for i in range(45)]
        batch = self.batch(rows, self.configuration({"farm_code": 0, "count": 1}))
        response = self.client.get(reverse("projects:form-data-import-batch", args=[self.form.pk, batch.pk]))
        self.assertEqual(len(response.context["mapping_ui"]["datasetRows"]), 45)
        self.assertEqual(len(response.context["mapping_ui"]["datasetRows"][0]["values"]), 4)
        self.assertNotIn("<script>alert(1)</script>", response.content.decode())
        self.assertEqual(FormData.objects.count(), 0)
        response = self.client.post(reverse("projects:form-data-import-batch", args=[self.form.pk, batch.pk]), {"action": "preview", "map_farm_code": "0", "map_count": "1"})
        self.assertEqual(len(response.context["mapping_ui"]["reviewRows"]), 45)
        self.assertEqual(response.context["mapping_ui"]["reviewRows"]["46"]["action"], "Create")
        self.assertContains(response, 'id="di-confirm-form"')
        self.assertNotContains(response, "di-review-tabs")
        self.assertEqual(FormData.objects.count(), 0)

    def test_invalid_values_update_without_losing_unmapped_data(self):
        record = self.create_record()
        batch = self.batch([["F01", "invalid"]], self.configuration({"farm_code": 0, "count": 1}, "update", "farm_code"))
        with patch.object(self.importer.service, "validate_and_update", side_effect=AssertionError("Must not validate")):
            self.importer.commit(batch.pk, "verified")
        record.refresh_from_db()
        self.assertEqual(record.form_data["count"], "invalid")
        self.assertEqual(record.form_data["remarks"], "Original")
        self.assertEqual(record.form_data["double_count"], 4)
        self.assertEqual(record.updated_by, self.user)

    def test_numeric_duplicate_matching_keys_remain_blocked(self):
        batch = self.batch([["01"], ["1"]], self.configuration({"count": 0}, "upsert", "count"))
        with self.assertRaisesMessage(DatasetImportError, "Duplicate matching"):
            self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.count(), 0)

    def test_missing_value_token_cannot_match_empty_identifiers(self):
        batch = self.batch([["NA"]], self.configuration({"count": 0}, "upsert", "count"))
        with self.assertRaisesMessage(DatasetImportError, "nonempty matching value"):
            self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.count(), 0)

    def child_fixture(self):
        parent = self.create_record("PARENT01")
        self.form.children = "12"
        self.form.save(update_fields=["children"])
        child = FormDefinition.objects.create(project=self.project, title="Animal", code=12, form_role="CHILD", active=1, form_defn=self.definition([{"name": "animal_id", "label": "Animal ID", "type": "text", "required": "yes"}]))
        return child, parent

    def child_batch(self, child, parent, rows, mode="create", match="animal_id", mapping=None):
        configuration = self.configuration(mapping or {"animal_id": 0}, mode, match)
        configuration["parent_id"] = parent.uuid
        return FormDataImportBatch.objects.create(form=child, user=self.user, filename="animals.csv", definition_hash=definition_hash(child), dataset={"headers": [f"column{i}" for i in range(len(rows[0]))], "rows": [{"number": i + 2, "values": row} for i, row in enumerate(rows)]}, configuration=configuration, status="previewed")

    def test_child_import_carries_parent_from_upload_through_confirmation(self):
        child, parent = self.child_fixture()
        url = reverse("projects:form-data-import", args=[child.pk]) + "?parent_id=" + parent.uuid
        page = self.client.get(url)
        self.assertContains(page, "PARENT01")
        self.assertEqual(page.context["parent_instance"].pk, parent.pk)
        response = self.client.post(url, {"dataset": SimpleUploadedFile("animals.csv", b"animal_id\nA01\nA02\n")})
        self.assertEqual(response.status_code, 302)
        batch_url = response.url
        batch = FormDataImportBatch.objects.get(form=child)
        self.assertEqual(batch.configuration["parent_id"], parent.uuid)
        page = self.client.get(batch_url)
        self.assertNotContains(page, 'name="map__parent_id"')
        self.assertContains(page, "Current parent")
        self.assertTrue(next(field for field in page.context["mapping_rows"] if field["name"] == "_parent_id")["locked"])
        self.assertEqual(page.context["parent_instance"].pk, parent.pk)
        other_parent = self.create_record("PARENT02")
        preview = self.client.post(batch_url + "?parent_id=" + other_parent.uuid, {"action": "preview", "mode": "create", "map_animal_id": "0", "parent_id": other_parent.uuid})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["parent_instance"].pk, parent.pk)
        self.assertEqual(FormData.objects.filter(form=child).count(), 0)
        batch.refresh_from_db()
        self.assertEqual(batch.configuration["parent_id"], parent.uuid)
        result = self.client.post(batch_url, {"action": "confirm", "confirmation_token": batch.configuration["confirmation_token"], "parent_id": other_parent.uuid})
        self.assertEqual(result.status_code, 302)
        self.assertEqual(list(FormData.objects.filter(form=child).values_list("parent_id", flat=True)), [parent.uuid, parent.uuid])
        complete = self.client.get(result.url)
        self.assertEqual(complete.context["import_url"], url)
        self.assertEqual(complete.context["data_url"], reverse("projects:form-data-instance", args=[parent.uuid]))

    def test_bound_parent_scopes_update_matching(self):
        child, parent = self.child_fixture()
        other_parent = self.create_record("PARENT02")
        importer = FormDatasetImporter(child, self.user)
        for selected_parent in (parent, other_parent):
            batch = self.child_batch(child, selected_parent, [["A01"]])
            importer.commit(batch.pk, "verified")
        batch = self.child_batch(child, parent, [["A01", "A02"]], "update", "animal_id", {"_match_key": 0, "animal_id": 1})
        result = importer.commit(batch.pk, "verified")
        self.assertEqual(result.updated_count, 1)
        self.assertEqual(FormData.objects.get(form=child, parent_id=parent.uuid).form_data["animal_id"], "A02")
        self.assertEqual(FormData.objects.get(form=child, parent_id=other_parent.uuid).form_data["animal_id"], "A01")

    def test_child_import_uses_mapped_parent_and_rejects_unrelated_origin(self):
        child, parent = self.child_fixture()
        other_parent = self.create_record("PARENT02")
        importer = FormDatasetImporter(child, self.user)
        batch = self.child_batch(child, parent, [["A01", other_parent.uuid]], mapping={"animal_id": 0, "_parent_id": 1})
        importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.get(form=child).parent_id, other_parent.uuid)
        self.assertEqual(self.client.get(reverse("projects:form-data-import", args=[self.form.pk]), {"parent_id": parent.uuid}).status_code, 404)
        self.assertEqual(self.client.get(reverse("projects:form-data-import", args=[child.pk]), {"parent_id": "unknown"}).status_code, 404)

    def test_bulk_child_excel_from_parent_detail_previews_and_imports_multiple_parents(self):
        child, parent = self.child_fixture()
        other = self.create_record("PARENT02")
        book = Workbook()
        book.active.append(["animal_id", "parent_id"])
        book.active.append(["A01", parent.uuid])
        book.active.append(["A02", other.uuid])
        content = io.BytesIO()
        book.save(content)
        url = reverse("projects:form-data-import", args=[child.pk]) + "?parent_id=" + parent.uuid
        uploaded = self.client.post(url, {"dataset": SimpleUploadedFile("animals.xlsx", content.getvalue())})
        self.assertEqual(uploaded.status_code, 302)
        page = self.client.get(uploaded.url)
        self.assertContains(page, 'name="map__parent_id"')
        self.assertNotContains(page, "Current parent")
        self.assertContains(page, "Parent links: dataset column")
        preview = self.client.post(uploaded.url, {"action": "preview", "map_animal_id": "0", "map__parent_id": "1"})
        self.assertEqual(preview.context["error_count"], 0)
        self.assertEqual(preview.context["prepared_count"], 2)
        self.assertEqual(FormData.objects.filter(form=child).count(), 0)
        batch = FormDataImportBatch.objects.get(form=child)
        confirmed = self.client.post(uploaded.url, {"action": "confirm", "confirmation_token": batch.configuration["confirmation_token"]})
        self.assertEqual(confirmed.status_code, 302)
        self.assertCountEqual(FormData.objects.filter(form=child).values_list("parent_id", flat=True), [parent.uuid, other.uuid])

    def test_bulk_parent_mapping_requires_valid_parent_for_every_row(self):
        child, parent = self.child_fixture()
        unrelated = FormDefinition.objects.create(project=self.project, title="Unrelated", code=90, active=1, form_defn=self.form.form_defn)
        outsider = self.create_record("OTHER")
        outsider.form = unrelated
        outsider.save(update_fields=["form"])
        for parent_value in ("", "unknown", outsider.uuid):
            batch = self.child_batch(child, parent, [["A01", parent.uuid], ["A02", parent_value]], mapping={"animal_id": 0, "_parent_id": 1})
            with self.assertRaises(DatasetImportError):
                FormDatasetImporter(child, self.user).commit(batch.pk, "verified")
            self.assertEqual(FormData.objects.filter(form=child).count(), 0)

    def test_bulk_updates_scope_matching_to_each_rows_parent(self):
        child, parent = self.child_fixture()
        other = self.create_record("PARENT02")
        importer = FormDatasetImporter(child, self.user)
        for selected_parent in (parent, other):
            importer.commit(self.child_batch(child, selected_parent, [["A01"]]).pk, "verified")
        batch = self.child_batch(child, parent, [["A01", "A02", parent.uuid], ["A01", "A03", other.uuid]], "update", "animal_id", {"_match_key": 0, "animal_id": 1, "_parent_id": 2})
        self.assertEqual(importer.commit(batch.pk, "verified").updated_count, 2)
        self.assertEqual(FormData.objects.get(form=child, parent_id=parent.uuid).form_data["animal_id"], "A02")
        self.assertEqual(FormData.objects.get(form=child, parent_id=other.uuid).form_data["animal_id"], "A03")

    def test_bulk_upsert_allows_same_matching_key_under_different_parents(self):
        child, parent = self.child_fixture()
        other = self.create_record("PARENT02")
        importer = FormDatasetImporter(child, self.user)
        rows = [["A01", parent.uuid], ["A01", other.uuid]]
        for expected_created, expected_updated in ((2, 0), (0, 2)):
            batch = self.child_batch(child, parent, rows, "upsert", "animal_id", {"animal_id": 0, "_parent_id": 1})
            result = importer.commit(batch.pk, "verified")
            self.assertEqual((result.created_count, result.updated_count), (expected_created, expected_updated))
        self.assertEqual(FormData.objects.filter(form=child).count(), 2)

    def test_deleted_parent_cannot_be_used_at_confirmation(self):
        child, parent = self.child_fixture()
        batch = self.child_batch(child, parent, [["A01"]])
        FormData.objects.filter(pk=parent.pk).update(deleted=1)
        with self.assertRaisesMessage(DatasetImportError, "Parent not found"):
            FormDatasetImporter(child, self.user).commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.filter(form=child).count(), 0)

    def test_removed_relationship_invalidates_previous_parent_preview(self):
        child, parent = self.child_fixture()
        batch = self.child_batch(child, parent, [["A01"]])
        importer = FormDatasetImporter(child, self.user)
        prepared, errors = importer.review(batch.dataset, batch.configuration)
        self.assertEqual((len(prepared), errors), (1, []))
        self.form.children = ""
        self.form.save(update_fields=["children"])
        with self.assertRaisesMessage(DatasetImportError, "Parent not found"):
            importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.filter(form=child).count(), 0)

    def test_discard_keeps_parent_context(self):
        child, parent = self.child_fixture()
        batch = self.child_batch(child, parent, [["A01"]])
        response = self.client.post(reverse("projects:form-data-import-batch", args=[child.pk, batch.pk]), {"action": "discard"})
        self.assertEqual(response.url, reverse("projects:form-data-import", args=[child.pk]) + "?parent_id=" + parent.uuid)
        self.assertFalse(FormDataImportBatch.objects.filter(pk=batch.pk).exists())

    def test_form_data_actions_are_only_shown_on_data_pages(self):
        from .ajax_datatable_views import FormsAjaxDatatableView
        child, parent = self.child_fixture()
        request = RequestFactory().get("/")
        request.user = self.user
        view = FormsAjaxDatatableView()
        view.request = request
        for form in (self.form, child):
            row = {}
            view.customize_row(row, form)
            for label in ("View Data", "Fill Form", "Import Data"):
                self.assertNotIn(label, row["actions"])
            self.assertIn("Edit form", row["actions"])
            self.assertIn("Integration", row["actions"])
            self.assertIn("Delete form", row["actions"])
        project_page = self.client.get(reverse("projects:data", args=[self.project.pk]))
        self.assertTrue(project_page.context["forms_json"][0]["fill_url"])
        self.assertTrue(project_page.context["forms_json"][0]["import_url"])
        detail = self.client.get(reverse("projects:form-data-instance", args=[parent.uuid]))
        child_link = detail.context["children_forms_json"][0]
        self.assertEqual(child_link["import_url"], reverse("projects:form-data-import", args=[child.pk]) + "?parent_id=" + parent.uuid)
        for page in (project_page, detail):
            self.assertContains(page, 'class="mt-3 flex flex-col items-start gap-2"')
            for icon in ("bx-table", "bx-plus", "bx-upload"):
                self.assertContains(page, f'class="bx {icon} shrink-0 text-xs" aria-hidden="true"')
            for label in ("View Data", "Fill Form", "Import Data"):
                self.assertContains(page, f'title="{label}"')
                self.assertContains(page, f'aria-label="{label}"')
                self.assertContains(page, f'>{label}</')
        self.assertNotContains(detail, "View Data (")

    def test_parent_context_enforces_membership_and_relationship(self):
        child, parent = self.child_fixture()
        unrelated_project = Project.objects.create(title="Other project", access="private")
        unrelated_form = FormDefinition.objects.create(project=unrelated_project, title="Other parent", code=13, active=1, form_defn=self.definition(self.fields))
        from django.utils import timezone
        FormData.objects.bulk_create([FormData(form=unrelated_form, uuid="outside-project", created_at=timezone.now(), form_data={})])
        ProjectMember.objects.create(project=self.project, member=self.other, active=True)
        self.other.user_permissions.add(Permission.objects.get(codename="add_formdata", content_type__app_label="projects"))
        self.client.force_login(self.other)
        url = reverse("projects:form-data-import", args=[child.pk])
        self.assertEqual(self.client.get(url, {"parent_id": "outside-project"}).status_code, 404)
        self.assertEqual(self.client.get(url, {"parent_id": parent.uuid}).status_code, 200)

    def test_import_ui_uses_production_manifest_assets(self):
        import tempfile
        from django.contrib.staticfiles.storage import staticfiles_storage
        from django.core.management import call_command
        from django.test import override_settings
        with tempfile.TemporaryDirectory() as directory:
            with override_settings(DEBUG=False, STATIC_ROOT=directory, STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"}}):
                call_command("collectstatic", interactive=False, verbosity=0)
                response = self.client.get(reverse("projects:form-data-import", args=[self.form.pk]))
                for name in ["css/dataset_import.css", "js/surveys/dataset_import.js"]:
                    self.assertContains(response, staticfiles_storage.url(name))
