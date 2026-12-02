import io
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from .dataset_import_service import DatasetImportError, FormDatasetImporter, definition_hash, read_dataset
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
        return {"mode": mode, "match_field": match, "date_format": "%Y-%m-%d", "missing_na": True, "mapping": mapping, "confirmation_token": "verified"}

    def batch(self, rows, configuration):
        width = max(len(row) for row in rows)
        return FormDataImportBatch.objects.create(form=self.form, user=self.user, filename="test.csv", definition_hash=definition_hash(self.form), status="validated", configuration=configuration, dataset={"headers": [f"column{i}" for i in range(width)], "rows": [{"number": i + 2, "values": row} for i, row in enumerate(rows)]})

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

    def test_invalid_row_prevents_all_writes(self):
        batch = self.batch([["F01", "4"], ["F02", "-1"]], self.configuration({"farm_code": 0, "count": 1}))
        with self.assertRaises(DatasetImportError):
            self.importer.commit(batch.pk, "verified")
        self.assertEqual(FormData.objects.count(), 0)
        batch.refresh_from_db()
        self.assertEqual(batch.status, "validated")

    def test_late_failure_rolls_back_earlier_rows(self):
        batch = self.batch([["F01", "4"], ["F02", "5"]], self.configuration({"farm_code": 0, "count": 1}))
        original = self.importer.service.validate_and_save
        calls = []
        def save(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise DatasetImportError("Simulated later failure")
            return original(*args, **kwargs)
        with patch.object(self.importer.service, "validate_and_save", side_effect=save):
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
        batch = FormDataImportBatch.objects.create(form=child, user=self.user, filename="animals.csv", definition_hash=definition_hash(child), dataset=dataset, configuration=configuration, status="validated")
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

    def test_upload_map_preview_confirm_endpoints(self):
        url = reverse("projects:form-data-import", args=[self.form.pk])
        response = self.client.post(url, {"dataset": SimpleUploadedFile("farm.csv", b"code,count\nF01,3\n")})
        self.assertEqual(response.status_code, 302)
        batch_url = response.url
        response = self.client.post(batch_url, {"action": "validate", "mode": "create", "match_field": "uuid", "date_format": "%Y-%m-%d", "map_farm_code": "0", "map_count": "1"})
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
        response = self.client.post(response.url, {"action": "validate", "mode": "update", "match_field": "farm_code", "date_format": "%Y-%m-%d", "map_farm_code": "0", "map_count": "1"})
        self.assertEqual(response.status_code, 403)

    def test_import_ui_progress_and_zero_index_mapping(self):
        response = self.client.get(reverse("projects:form-data-import", args=[self.form.pk]))
        self.assertEqual(response.context["stage"], 1)
        self.assertContains(response, "Form template")
        batch = self.batch([["F01", "3"]], self.configuration({"farm_code": 0, "count": 1}))
        response = self.client.get(reverse("projects:form-data-import-batch", args=[self.form.pk, batch.pk]))
        self.assertEqual(response.context["stage"], 2)
        self.assertEqual(response.context["mapping_ui"]["mapping"]["farm_code"], "0")
        self.assertEqual(response.context["columns"][0]["sample"], "F01")
        self.assertContains(response, "Source sample")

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
