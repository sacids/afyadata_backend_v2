import json
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import FormData, FormDefinition, Project


@override_settings(DEBUG=True)
class WebFormParentLinkTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("web-linker", "link@example.invalid", None)
        self.client.force_login(self.user)
        self.project = Project.objects.create(title="Parent selection", access="private")
        self.parent_form = self.form("Owner", 201, children="202", root=True)
        self.child = self.form("Farm", 202)
        self.first = self.record(self.parent_form, "Owner Alpha")
        self.second = self.record(self.parent_form, "Owner Beta")
        self.url = reverse("projects:form-fill", args=[self.child.pk])
        self.options_url = reverse("projects:form-fill-parents", args=[self.child.pk])
        self.enterContext(patch("apps.projects.tasks.push_formdata_payload_task.delay"))
        self.enterContext(patch("apps.projects.tasks.predict_disease_task.delay"))

    def form(self, title, code, children="", root=False):
        fields = {"count": {"name": "count", "type": "integer", "label": "Count", "required": "yes", "constraint": ". >= 0"}, "double": {"name": "double", "type": "calculate", "calculation": "${count} * 2"}}
        definition = {"pages": [{"type": "group", "name": "main", "fields": [fields]}]}
        return FormDefinition.objects.create(project=self.project, title=title, code=code, children=children, is_root=root, active=1, form_defn=json.dumps(definition))

    def record(self, form, title, deleted=0):
        instance = FormData(form=form, uuid=str(uuid.uuid4()), title=title, form_data={"count": 2}, deleted=deleted, created_at=timezone.now())
        FormData.objects.bulk_create([instance])
        return instance

    def test_direct_child_form_shows_parent_selector_and_matching_style(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="_web_parent_id"')
        self.assertContains(response, "select2.min.js")
        self.assertContains(response, "select2.min.css")
        self.assertContains(response, 'x-ref="parentSelect"')
        self.assertNotContains(response, 'class="wf-parent-search"')
        self.assertNotContains(response, "Next parent results")
        self.assertContains(response, "css/web_fill.css")
        self.assertContains(response, 'class="di-button di-primary"')
        self.assertTrue(response.context["parent_required"])
        self.assertFalse(response.context["parent_locked"])
        self.assertEqual(FormData.objects.filter(form=self.child).count(), 0)
        root = self.client.get(reverse("projects:form-fill", args=[self.parent_form.pk]))
        self.assertNotContains(root, 'name="_web_parent_id"')

    def test_parent_search_only_returns_active_related_project_records(self):
        self.record(self.parent_form, "Deleted", deleted=1)
        unrelated = self.form("Unrelated", 301, root=True)
        self.record(unrelated, "Unrelated")
        inactive = self.form("Inactive", 302, children="202", root=True)
        inactive.active = 0
        inactive.save(update_fields=["active"])
        self.record(inactive, "Inactive")
        foreign = self.form("Foreign", 303, children="202", root=True)
        foreign.project = Project.objects.create(title="Foreign", access="private")
        foreign.save(update_fields=["project"])
        self.record(foreign, "Foreign")
        data = self.client.get(self.options_url).json()
        self.assertEqual({row["uuid"] for row in data["results"]}, {self.first.uuid, self.second.uuid})
        self.assertEqual(self.client.get(self.options_url, {"q": "Beta"}).json()["results"][0]["uuid"], self.second.uuid)
        self.assertEqual(self.client.get(self.options_url, {"q": self.first.uuid}).json()["results"][0]["uuid"], self.first.uuid)

    def test_parent_results_are_paged(self):
        for i in range(30):
            self.record(self.parent_form, f"Extra {i}")
        first = self.client.get(self.options_url).json()
        second = self.client.get(self.options_url, {"page": 2}).json()
        self.assertEqual((len(first["results"]), first["has_more"]), (25, True))
        self.assertEqual((len(second["results"]), second["has_more"]), (7, False))
        self.assertFalse({row["uuid"] for row in first["results"]} & {row["uuid"] for row in second["results"]})

    def test_parent_labels_prefer_name_over_stored_sex_title(self):
        FormData.objects.filter(pk=self.first.pk).update(title="female", form_data={"name": "Example Owner", "sex": "female"})
        result = self.client.get(self.options_url, {"q": self.first.uuid}).json()["results"][0]
        self.assertEqual(result["label"], "Owner / Example Owner")
        response = self.client.post(self.url, {"count": "-2", "_web_parent_id": self.first.uuid})
        self.assertContains(response, f'<option value="{self.first.uuid}" selected>Owner / Example Owner</option>', status_code=400)
        self.assertEqual(response.context["parent_config"]["selected"]["label"], result["label"])

    def test_parent_label_title_field_and_uuid_fallbacks(self):
        for data, expected in (
            ({"name": "", "title": "Named record"}, "Named record"),
            ({"name": "  ", "title": None, "sex": "male"}, self.first.uuid),
            ({"owner_name": "Owner alias"}, "Owner alias"),
            ({"full_name": "Full name"}, "Full name"),
            ([], self.first.uuid),
        ):
            with self.subTest(data=data):
                FormData.objects.filter(pk=self.first.pk).update(title="male", form_data=data)
                result = self.client.get(self.options_url, {"q": self.first.uuid}).json()["results"][0]
                self.assertEqual(result["label"], "Owner / " + expected)

    def test_parent_required_even_when_browser_validation_is_bypassed(self):
        response = self.client.post(self.url, {"count": "3"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("_web_parent_id", response.context["errors"])
        self.assertEqual(FormData.objects.filter(form=self.child).count(), 0)

    def test_selected_parent_is_saved_with_calculated_values(self):
        response = self.client.post(self.url, {"count": "3", "_web_parent_id": self.second.uuid})
        self.assertEqual(response.status_code, 302)
        saved = FormData.objects.get(form=self.child)
        self.assertEqual(saved.parent_id, self.second.uuid)
        self.assertEqual(saved.form_data["double"], 6)
        self.assertNotIn("_web_parent_id", saved.form_data)
        self.assertEqual(saved.created_by, self.user)

    def test_invalid_or_deleted_parent_is_not_accepted(self):
        unrelated = self.record(self.child, "Unrelated")
        deleted = self.record(self.parent_form, "Deleted", deleted=1)
        for identifier in (unrelated.uuid, deleted.uuid, str(uuid.uuid4())):
            response = self.client.post(self.url, {"count": "3", "_web_parent_id": identifier})
            self.assertEqual(response.status_code, 404)
        self.assertEqual(FormData.objects.filter(form=self.child).count(), 1)

    def test_selected_parent_survives_validation_errors(self):
        response = self.client.post(self.url, {"count": "-2", "_web_parent_id": self.second.uuid})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.context["parent_config"]["selected"]["uuid"], self.second.uuid)
        self.assertContains(response, 'name="_web_parent_id"', status_code=400)
        self.assertFalse(response.context["parent_locked"])
        self.assertEqual(FormData.objects.filter(form=self.child).count(), 0)

    def test_opened_parent_is_fixed_and_edit_preserves_link(self):
        url = self.url + "?parent_id=" + self.first.uuid
        page = self.client.get(url)
        self.assertNotContains(page, 'name="_web_parent_id"')
        self.assertContains(page, self.first.uuid)
        response = self.client.post(url, {"count": "3", "_web_parent_id": self.second.uuid})
        self.assertEqual(response.status_code, 302)
        saved = FormData.objects.get(form=self.child)
        self.assertEqual(saved.parent_id, self.first.uuid)
        edit_url = reverse("projects:form-data-edit", args=[saved.uuid])
        page = self.client.get(edit_url)
        self.assertNotContains(page, 'name="_web_parent_id"')
        self.assertEqual(page.context["parent_instance"].pk, self.first.pk)
        self.assertEqual(self.client.post(edit_url, {"count": "4", "_web_parent_id": self.second.uuid}).status_code, 302)
        saved.refresh_from_db()
        self.assertEqual(saved.parent_id, self.first.uuid)

    def test_nonmember_cannot_search_parent_data(self):
        outsider = get_user_model().objects.create_user("outside")
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(self.options_url).status_code, 404)
