import csv
import io
import json
import uuid

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .dataset_import_service import DatasetImportError, FormDatasetImporter, definition_hash, read_dataset
from .models import FormData, FormDataImportBatch, FormDefinition, Project


@override_settings(DEBUG=True)
class DatasetSubmissionUUIDTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("uuid-importer", "uuid@example.invalid", None)
        self.project = Project.objects.create(title="Linked import tests", access="private")
        self.owner = FormDefinition.objects.create(project=self.project, title="Owner", code=401, active=1, is_root=True, children="402", form_defn=self.definition({"name": {"type": "text", "label": "Name"}}))
        self.farm = FormDefinition.objects.create(project=self.project, title="Farm", code=402, active=1, is_root=False, form_role="ROOT", form_defn=self.definition({"district": {"type": "text", "label": "District"}, "count": {"type": "integer", "label": "Count"}}))
        self.client.force_login(self.user)

    def definition(self, fields):
        return json.dumps({"pages": [{"type": "group", "name": "main", "fields": [{key: {"name": key, **field} for key, field in fields.items()}]}]})

    def csv_bytes(self, headers, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output); writer.writerow(headers); writer.writerows(rows)
        return output.getvalue().encode()

    def batch(self, form, headers, rows, mode="create", match="uuid", parent=None, mapping=None):
        importer = FormDatasetImporter(form, self.user)
        dataset = read_dataset(SimpleUploadedFile("linked.csv", self.csv_bytes(headers, rows)))
        mapping = importer.suggest_mapping(headers) if mapping is None else mapping
        configuration = importer.configuration({"mode": mode, "match_field": match, "missing_na": "on", **{"map_" + name: str(index) for name, index in mapping.items()}}, len(headers))
        configuration["confirmation_token"] = "previewed"
        if parent:
            configuration["parent_id"] = parent.uuid
        batch = FormDataImportBatch.objects.create(form=form, user=self.user, filename="linked.csv", definition_hash=definition_hash(form), configuration=configuration, dataset=dataset, status="previewed")
        return importer, batch

    def import_owner(self, identifier=None, source_id=""):
        identifier = identifier or str(uuid.uuid4())
        importer, batch = self.batch(self.owner, ["UUID", "Name", "_source_id"], [[identifier, "Example owner", source_id]])
        importer.commit(batch.pk, "previewed")
        return FormData.objects.get(uuid=str(uuid.UUID(identifier)))

    def test_supplied_uuid_is_preserved_in_preview_and_saved_identity(self):
        identifier = str(uuid.uuid4())
        importer, batch = self.batch(self.owner, ["UUID", "Name"], [[identifier, "Example"]])
        prepared, errors = importer.review(batch.dataset, batch.configuration)
        self.assertEqual(errors, [])
        self.assertEqual(prepared[0]["uuid"], identifier)
        self.assertEqual(FormData.objects.count(), 0)
        importer.commit(batch.pk, "previewed")
        instance = FormData.objects.get()
        self.assertEqual((instance.uuid, instance.original_uuid), (identifier, identifier))
        self.assertNotIn("_uuid", instance.form_data)
        self.assertIsInstance(instance.pk, int)

    def test_blank_uuid_generates_an_identity(self):
        importer, batch = self.batch(self.owner, ["UUID", "Name"], [["", "Example"]])
        importer.commit(batch.pk, "previewed")
        instance = FormData.objects.get()
        self.assertEqual(str(uuid.UUID(instance.uuid)), instance.uuid)
        self.assertEqual(instance.original_uuid, instance.uuid)

    def test_owner_then_farm_linkage_using_supplied_csv_uuids(self):
        owner_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        farm_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        owners, owner_batch = self.batch(self.owner, ["UUID", "Name"], [[value, "Example"] for value in owner_ids])
        owners.commit(owner_batch.pk, "previewed")
        farms, farm_batch = self.batch(self.farm, ["UUID", "Farm ID", "District", "Linkage Owner UUID"], [[farm_ids[i], "F00" + str(i), "Example district", owner_ids[i]] for i in range(2)])
        self.assertEqual(farm_batch.configuration["mapping"], {"_uuid": 0, "_source_id": 1, "_parent_id": 3, "district": 2})
        farms.commit(farm_batch.pk, "previewed")
        for i in range(2):
            self.assertEqual(FormData.objects.get(uuid=farm_ids[i]).parent_id, owner_ids[i])
        farm_batch.refresh_from_db()
        self.assertEqual(farm_batch.source_records, {"F000": farm_ids[0], "F001": farm_ids[1]})

    def test_uuid_column_supports_upsert_and_does_not_change_existing_identity(self):
        original = self.import_owner()
        added = str(uuid.uuid4())
        importer, batch = self.batch(self.owner, ["UUID", "Name"], [[original.uuid, "Updated"], [added, "Added"]], mode="upsert")
        result = importer.commit(batch.pk, "previewed")
        self.assertEqual((result.created_count, result.updated_count), (1, 1))
        original.refresh_from_db()
        self.assertEqual(original.form_data["name"], "Updated")
        self.assertEqual(original.original_uuid, original.uuid)
        self.assertEqual(FormData.objects.count(), 2)

    def test_updates_cannot_replace_the_uuid_of_a_matched_record(self):
        original = self.import_owner()
        importer, batch = self.batch(self.owner, ["UUID", "Name", "Matching value"], [[str(uuid.uuid4()), "Changed", original.uuid]], mode="update")
        with self.assertRaisesMessage(DatasetImportError, "Existing UUIDs cannot be changed"):
            importer.commit(batch.pk, "previewed")
        original.refresh_from_db()
        self.assertEqual(original.form_data["name"], "Example owner")

    def test_invalid_or_duplicate_uuids_block_entire_file(self):
        identifier = str(uuid.uuid4())
        for rows, message in [([["not-a-uuid", "Example"]], "valid UUID"), ([[identifier, "First"], [identifier.upper(), "Second"]], "Duplicate submission UUID")]:
            importer, batch = self.batch(self.owner, ["UUID", "Name"], rows)
            with self.assertRaisesMessage(DatasetImportError, message):
                importer.commit(batch.pk, "previewed")
            self.assertEqual(FormData.objects.count(), 0)

    def test_existing_or_deleted_uuid_is_not_reused_for_create(self):
        existing = self.import_owner()
        for deleted in (0, 1):
            FormData.objects.filter(pk=existing.pk).update(deleted=deleted)
            importer, batch = self.batch(self.owner, ["UUID", "Name"], [[existing.uuid.upper(), "Duplicate"]])
            with self.assertRaisesMessage(DatasetImportError, "UUID already exists"):
                importer.commit(batch.pk, "previewed")
        self.assertEqual(FormData.objects.count(), 1)

    def test_uuid_collision_in_another_form_is_not_reused(self):
        parent = self.import_owner()
        importer, batch = self.batch(self.farm, ["UUID", "District", "parent_id"], [[parent.uuid, "Example", parent.uuid]])
        with self.assertRaisesMessage(DatasetImportError, "UUID already exists"):
            importer.commit(batch.pk, "previewed")
        self.assertEqual(FormData.objects.filter(form=self.farm).count(), 0)

    def test_linked_parents_accept_standard_uuid_representations_and_source_ids(self):
        parent = self.import_owner(source_id="OWNER-EXTERNAL")
        for parent_value in ("{" + parent.uuid.upper() + "}", "OWNER-EXTERNAL"):
            importer, batch = self.batch(self.farm, ["UUID", "District", "parent_id"], [[str(uuid.uuid4()), "Example", parent_value]])
            importer.commit(batch.pk, "previewed")
        self.assertEqual(list(FormData.objects.filter(form=self.farm).values_list("parent_id", flat=True)), [parent.uuid, parent.uuid])

    def test_parent_column_overrides_opened_parent_for_each_row(self):
        parent, other = self.import_owner(), self.import_owner()
        importer, batch = self.batch(self.farm, ["UUID", "District", "Linkage Owner UUID"], [[str(uuid.uuid4()), "Example", p.uuid] for p in (parent, other)], parent=parent, mapping={"_uuid": 0, "district": 1})
        importer.commit(batch.pk, "previewed")
        self.assertCountEqual(FormData.objects.filter(form=self.farm).values_list("parent_id", flat=True), [parent.uuid, other.uuid])

    def test_linkage_header_alias_only_matches_a_related_parent_form(self):
        self.farm.children = "403"; self.farm.save(update_fields=["children"])
        animal = FormDefinition.objects.create(project=self.project, title="Animal", code=403, active=1, form_role="CHILD", form_defn=self.definition({"animal": {"type": "text"}}))
        importer = FormDatasetImporter(animal, self.user)
        self.assertEqual(importer.suggest_mapping(["UUID", "Linkage Owner UUID", "Linkage Farm UUID", "Farm ID"]), {"_uuid": 0, "_parent_id": 2})

    def test_non_root_flag_requires_linkage_even_when_role_is_root(self):
        importer, batch = self.batch(self.farm, ["UUID", "District"], [[str(uuid.uuid4()), "Example"]])
        with self.assertRaisesMessage(DatasetImportError, "parent UUID"):
            importer.commit(batch.pk, "previewed")
        self.assertEqual(FormData.objects.count(), 0)

    def test_confirmation_rechecks_for_uuid_collisions_since_preview(self):
        identifier = str(uuid.uuid4())
        importer, batch = self.batch(self.owner, ["UUID", "Name"], [[identifier, "Example"]])
        self.assertEqual(importer.review(batch.dataset, batch.configuration)[1], [])
        FormData.objects.bulk_create([FormData(form=self.farm, uuid=identifier, form_data={}, created_at=timezone.now())])
        with self.assertRaisesMessage(DatasetImportError, "UUID already exists"):
            importer.commit(batch.pk, "previewed")
        self.assertEqual(FormData.objects.count(), 1)

    def test_previous_import_policy_requires_a_new_preview(self):
        importer, batch = self.batch(self.owner, ["UUID", "Name"], [[str(uuid.uuid4()), "Example"]])
        batch.configuration["import_policy"] = "unvalidated-v1"
        batch.save(update_fields=["configuration"])
        with self.assertRaisesMessage(DatasetImportError, "Preview this upload again"):
            importer.commit(batch.pk, "previewed")

    def test_preview_page_displays_provided_uuid_without_saving_submission(self):
        identifier = str(uuid.uuid4())
        url = reverse("projects:form-data-import", args=[self.owner.pk])
        uploaded = self.client.post(url, {"dataset": SimpleUploadedFile("owners.csv", self.csv_bytes(["UUID", "Name"], [[identifier, "Example"]]))})
        preview = self.client.post(uploaded.url, {"action": "preview", "map__uuid": "0", "map_name": "1"})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["previews"][0]["record"], identifier)
        self.assertContains(preview, identifier)
        self.assertEqual(FormData.objects.count(), 0)

    def test_internal_database_id_is_not_inferred_from_an_id_column(self):
        importer = FormDatasetImporter(self.owner, self.user)
        self.assertEqual(importer.suggest_mapping(["id", "Name"]), {"name": 1})
