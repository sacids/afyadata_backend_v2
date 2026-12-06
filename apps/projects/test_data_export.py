import csv
import io
import json
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import FormData, FormDefinition, Project


@override_settings(DEBUG=True)
class LinkedDataExportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("exporter", "export@example.invalid", None)
        self.client.force_login(self.user)
        self.project = Project.objects.create(title="Export test", access="private")
        self.owner = self.form("Owner", 401, "402,404", True)
        self.farm = self.form("Farm", 402, "403")
        self.animal = self.form("Animal", 403)
        self.visit = self.form("Visit", 404)
        self.first = self.record(self.owner, "Owner one")
        self.second = self.record(self.owner, "Owner two")
        self.empty = self.record(self.owner, "No children")
        self.farm1 = self.record(self.farm, "Farm one", self.first)
        self.farm2 = self.record(self.farm, "Farm two", self.first)
        self.farm3 = self.record(self.farm, "Other owner's farm", self.second)
        self.animal1 = self.record(self.animal, "Animal one", self.farm1)
        self.animal2 = self.record(self.animal, "Animal two", self.farm1)
        self.visit1 = self.record(self.visit, "Visit one", self.first)
        self.record(self.farm, "Deleted farm", self.first, deleted=1)

    def form(self, title, code, children="", root=False):
        definition = {"pages": [{"type": "group", "name": "main", "fields": [{"name": {"name": "name", "type": "text", "label": "Name"}}]}]}
        return FormDefinition.objects.create(project=self.project, title=title, code=code, children=children, is_root=root, active=1, form_defn=json.dumps(definition))

    def record(self, form, name, parent=None, deleted=0):
        record = FormData(form=form, uuid=str(uuid.uuid4()), title=name, form_data={"name": name}, parent_id=parent.uuid if parent else None, deleted=deleted, created_at=timezone.now())
        FormData.objects.bulk_create([record])
        return record

    def export(self, form=None, **query):
        response = self.client.get(reverse("projects:form-data-export", args=[(form or self.owner).pk]), query)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(".csv.csv", response["Content-Disposition"])
        return list(csv.DictReader(io.StringIO(response.content.decode())))

    def test_own_export_and_all_child_data_are_not_parent_scoped(self):
        rows = self.export(self.farm)
        self.assertEqual(len(rows), 3)
        self.assertEqual({row["Parent UUID"] for row in rows}, {self.first.uuid, self.second.uuid})
        self.assertEqual({row["Name"] for row in rows}, {"Farm one", "Farm two", "Other owner's farm"})
        self.assertFalse(any("Owner" in column for column in rows[0]))
        response = self.client.get(reverse("projects:form-data", args=[self.farm.pk]))
        self.assertEqual(len(response.json()["data"]), 3)
        response = self.client.get(reverse("projects:form-data", args=[self.farm.pk]), {"parent_id": self.first.uuid})
        self.assertEqual(len(response.json()["data"]), 2)

    def test_combined_export_repeats_ancestors_without_sibling_cartesian_products(self):
        rows = self.export(include_children="1")
        self.assertEqual(len(rows), 6)
        first_rows = [row for row in rows if row["Owner [401] / UUID"] == self.first.uuid]
        self.assertEqual(len(first_rows), 4)
        animal_rows = [row for row in first_rows if row["Animal [403] / UUID"]]
        self.assertEqual(len(animal_rows), 2)
        self.assertTrue(all(row["Farm [402] / UUID"] == self.farm1.uuid for row in animal_rows))
        self.assertTrue(all(row["Animal [403] / Parent UUID"] == self.farm1.uuid for row in animal_rows))
        visit_row = next(row for row in first_rows if row["Visit [404] / UUID"])
        self.assertEqual(visit_row["Farm [402] / UUID"], "")
        empty_row = next(row for row in rows if row["Owner [401] / UUID"] == self.empty.uuid)
        self.assertEqual(empty_row["Farm [402] / UUID"], "")
        self.assertNotIn("Deleted farm", str(rows))

    def test_combined_export_respects_submission_and_parent_filters(self):
        rows = self.export(include_children="1", submission_id=self.second.uuid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Farm [402] / UUID"], self.farm3.uuid)
        rows = self.export(self.farm, include_children="1", parent_id=self.first.uuid)
        self.assertEqual(len(rows), 3)
        self.assertEqual({row["Farm [402] / Parent UUID"] for row in rows}, {self.first.uuid})
        self.assertEqual(self.export(submission_id=self.farm1.uuid), [])

    def test_export_excludes_cross_project_and_unrelated_records_and_handles_cycles(self):
        other_project = Project.objects.create(title="Other", access="private")
        foreign = self.form("Foreign", 999)
        foreign.project = other_project
        foreign.save(update_fields=["project"])
        self.owner.children = "402,404,999"
        self.owner.save(update_fields=["children"])
        self.record(foreign, "Foreign data", self.first)
        self.record(self.animal, "Wrong parent form", self.first)
        self.animal.children = "401,403"
        self.animal.save(update_fields=["children"])
        rows = self.export(include_children="1")
        self.assertNotIn("Foreign data", str(rows))
        self.assertNotIn("Wrong parent form", str(rows))
        self.assertEqual(len(rows), 6)

    def test_csv_formulas_are_escaped(self):
        FormData.objects.filter(pk=self.empty.pk).update(form_data={"name": "=HYPERLINK(1)"})
        row = self.export(submission_id=self.empty.uuid)[0]
        self.assertEqual(row["Name"], "'=HYPERLINK(1)")
        FormData.objects.filter(pk=self.empty.pk).update(form_data={"name": -2})
        self.assertEqual(self.export(submission_id=self.empty.uuid)[0]["Name"], "-2")

    def test_child_without_field_definition_still_exports_its_identity(self):
        self.visit.form_defn = "{}"
        self.visit.save(update_fields=["form_defn"])
        rows = self.export(include_children="1", submission_id=self.first.uuid)
        self.assertTrue(any(row["Visit [404] / UUID"] == self.visit1.uuid for row in rows))

    def test_all_forms_navigation_and_child_detail_link(self):
        url = reverse("projects:data", args=[self.project.pk])
        response = self.client.get(url, {"form_id": str(self.farm.pk)})
        self.assertEqual(response.context["initial_form_id"], str(self.farm.pk))
        self.assertEqual(len(response.context["forms_json"]), 4)
        child = next(form for form in response.context["forms_json"] if form["id"] == self.farm.pk)
        self.assertTrue(child["has_children"])
        detail = self.client.get(reverse("projects:form-data-instance", args=[self.first.uuid]))
        child = next(form for form in detail.context["children_forms_json"] if form["id"] == self.farm.pk)
        self.assertEqual(child["all_data_url"], url + "?form_id=" + str(self.farm.pk))
        self.assertContains(detail, "View all data")
        self.assertContains(detail, "With children")

    def test_nonmember_cannot_export_or_browse_project(self):
        outsider = get_user_model().objects.create_user("outsider", password="example")
        from django.contrib.auth.models import Permission
        outsider.user_permissions.add(*Permission.objects.filter(codename__in=["view_formdefinition", "view_project"]))
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("projects:form-data-export", args=[self.owner.pk]), {"include_children": "1"}).status_code, 404)
        self.assertEqual(self.client.get(reverse("projects:data", args=[self.project.pk]), {"form_id": str(self.farm.pk)}).status_code, 404)
