import json
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import FormData, FormDefinition, Project, ProjectMember


@override_settings(DEBUG=True)
class FormDataDeleteTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("delete-admin", "delete@example.invalid", None)
        self.other = get_user_model().objects.create_user("delete-member")
        self.project = Project.objects.create(title="Delete tests", access="private")
        definition = json.dumps({"pages": [{"type": "group", "name": "main", "fields": [{"name": {"name": "name", "type": "text", "label": "Name"}}]}]})
        self.form = FormDefinition.objects.create(project=self.project, title="Farm", code=301, active=1, is_root=True, children="302", form_defn=definition)
        self.child = FormDefinition.objects.create(project=self.project, title="Animal", code=302, active=1, form_role="CHILD", form_defn=definition)
        self.url = reverse("projects:form-data-delete", args=[self.form.pk])
        self.client.force_login(self.user)

    def record(self, form=None, parent=None, identifier=None):
        instance = FormData(form=form or self.form, uuid=identifier or str(uuid.uuid4()), parent_id=parent.uuid if parent else None, title="Example submission", form_data={"name": "Example"}, created_at=timezone.now(), created_by=self.other, synced=1)
        FormData.objects.bulk_create([instance])
        return instance

    def delete(self, ids, url=None, **extra):
        return self.client.post(url or self.url, {"ids": ids, **extra}, content_type="application/json")

    def test_single_delete_is_audited_soft_delete(self):
        record = self.record()
        original_data, original_created = record.form_data.copy(), record.created_at
        with patch.object(FormData, "save", side_effect=AssertionError("Do not trigger workflow/change-form saves")):
            response = self.delete([record.uuid])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"deleted_count": 1})
        record.refresh_from_db()
        self.assertEqual(record.deleted, 1)
        self.assertEqual(record.updated_by, self.user)
        self.assertEqual(record.last_updated_by, self.user)
        self.assertEqual(record.created_by, self.other)
        self.assertEqual(record.created_at, original_created)
        self.assertEqual(record.form_data, original_data)
        self.assertEqual(record.synced, 0)
        data = self.client.get(reverse("projects:form-data", args=[self.form.pk])).json()["data"]
        self.assertEqual(data, [])
        self.assertEqual(self.client.get(reverse("projects:form-data-instance", args=[record.uuid])).status_code, 404)

    def test_bulk_delete_only_removes_selected(self):
        first, second, remaining = self.record(), self.record(), self.record()
        self.assertEqual(self.delete([first.uuid, second.uuid]).json()["deleted_count"], 2)
        self.assertEqual(list(FormData.objects.filter(deleted=0).values_list("pk", flat=True)), [remaining.pk])

    def test_invalid_or_stale_selection_is_all_or_nothing(self):
        record = self.record()
        for ids in ([record.uuid, "missing"], ["missing"]):
            self.assertEqual(self.delete(ids).status_code, 409)
        record.refresh_from_db()
        self.assertEqual(record.deleted, 0)
        self.assertEqual(self.delete([record.uuid]).status_code, 200)
        self.assertEqual(self.delete([record.uuid]).status_code, 409)

    def test_cannot_delete_across_forms_or_parents(self):
        first, second = self.record(), self.record()
        child = self.record(self.child, parent=first)
        child_url = reverse("projects:form-data-delete", args=[self.child.pk])
        self.assertEqual(self.delete([child.uuid]).status_code, 409)
        self.assertEqual(self.delete([child.uuid], url=child_url, parent_id=second.uuid).status_code, 409)
        self.assertEqual(self.delete([child.uuid], url=child_url, parent_id=first.uuid).status_code, 200)
        self.assertEqual(FormData.objects.filter(form=self.form, deleted=0).count(), 2)

    def test_parent_with_children_blocks_entire_delete(self):
        first, second = self.record(), self.record()
        child = self.record(self.child, parent=first)
        response = self.delete([first.uuid, second.uuid])
        self.assertEqual(response.status_code, 409)
        self.assertIn("child submissions", response.json()["error"])
        self.assertEqual(FormData.objects.filter(deleted=1).count(), 0)
        self.delete([child.uuid], url=reverse("projects:form-data-delete", args=[self.child.pk]), parent_id=first.uuid)
        self.assertEqual(self.delete([first.uuid, second.uuid]).status_code, 200)

    def test_duplicate_uuids_are_not_deleted_ambiguously(self):
        first = self.record()
        self.record(identifier=first.uuid)
        self.assertEqual(self.delete([first.uuid]).status_code, 409)
        self.assertEqual(FormData.objects.filter(deleted=1).count(), 0)

    def test_membership_and_delete_permission_required(self):
        record = self.record()
        self.client.force_login(self.other)
        self.assertEqual(self.delete([record.uuid]).status_code, 403)
        permission = Permission.objects.get(codename="delete_formdata", content_type__app_label="projects")
        self.other.user_permissions.add(permission)
        self.assertEqual(self.delete([record.uuid]).status_code, 404)
        ProjectMember.objects.create(project=self.project, member=self.other, active=True)
        self.assertEqual(self.delete([record.uuid]).status_code, 200)

    def test_login_csrf_and_post_required(self):
        record = self.record()
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.logout()
        self.assertEqual(self.delete([record.uuid]).status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, {"ids": [record.uuid]}, content_type="application/json").status_code, 403)
        record.refresh_from_db()
        self.assertEqual(record.deleted, 0)

    def test_malformed_requests_and_invalid_parents_do_not_delete(self):
        record = self.record()
        for payload in ({}, {"ids": []}, {"ids": "bad"}, {"ids": [1]}, {"ids": [""]}, {"ids": ["\x00"]}, {"ids": ["\ud800"]}, {"ids": ["x"] * 1001}, {"ids": [record.uuid], "parent_id": None}):
            with self.subTest(payload=type(payload.get("ids"))):
                self.assertEqual(self.client.post(self.url, payload, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(self.url, "not-json", content_type="application/json").status_code, 400)
        self.assertEqual(self.delete([record.uuid], parent_id="missing").status_code, 404)
        self.assertEqual(FormData.objects.filter(deleted=1).count(), 0)

    def test_controls_require_delete_permission_and_counts_exclude_deleted(self):
        from .ajax_datatable_views import FormsAjaxDatatableView
        record = self.record()
        project_url = reverse("projects:data", args=[self.project.pk])
        self.assertContains(self.client.get(project_url), "Delete selected")
        self.delete([record.uuid])
        request = RequestFactory().get("/"); request.user = self.user
        view = FormsAjaxDatatableView(); view.request = request
        row = {}; view.customize_row(row, self.form)
        self.assertIn(">0</span>", row["submission_count"])
        ProjectMember.objects.create(project=self.project, member=self.other, active=True)
        self.other.user_permissions.add(Permission.objects.get(codename="view_project", content_type__app_label="projects"))
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(project_url), "Delete selected")

    def test_collected_delete_script_is_available_in_production(self):
        import tempfile
        from django.contrib.staticfiles.storage import staticfiles_storage
        from django.core.management import call_command
        parent = self.record()
        with tempfile.TemporaryDirectory() as directory:
            with override_settings(DEBUG=False, STATIC_ROOT=directory, STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"}}):
                call_command("collectstatic", interactive=False, verbosity=0)
                asset = staticfiles_storage.url("js/surveys/form_data_actions.js")
                self.assertContains(self.client.get(reverse("projects:data", args=[self.project.pk])), asset)
                self.assertContains(self.client.get(reverse("projects:form-data-instance", args=[parent.uuid])), asset)
                style = staticfiles_storage.url("css/form_data_table.css")
                self.assertContains(self.client.get(reverse("projects:data", args=[self.project.pk])), style)
                self.assertContains(self.client.get(reverse("projects:form-data-instance", args=[parent.uuid])), style)
