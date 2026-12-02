import json
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .location_summary import boundary_index, location_fields, normalized_location, parse_result_mapping, result_fields, summarize_locations, wilson_interval
from .models import FormData, FormDefinition, Project, ProjectMember


@override_settings(STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class FormLocationSummaryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("location-admin", "map@example.invalid", None)
        self.project = Project.objects.create(title="Location tests", access="private")
        self.fields = [
            {"name": "district", "label": "District", "type": "select_one", "options": [
                {"name": "D01", "label": "Morogoro DC"}, {"name": "D02", "label": "Morogoro MC"},
                {"name": "D03", "label": "Unknown council"},
            ]},
            {"name": "region", "label": "Region", "type": "text"},
            {"name": "district_id", "type": "calculate", "calculation": "1"},
            {"name": "lab_result", "label": "Laboratory result", "type": "select_one", "options": [{"name": "P", "label": "Positive"}, {"name": "N", "label": "Negative"}, {"name": "D", "label": "Doubtful"}]},
        ]
        self.form = FormDefinition.objects.create(project=self.project, title="Location form", code=912, form_defn=self.definition(self.fields))
        self.url = reverse("projects:form-data-location-summary", kwargs={"pk": self.form.pk})
        self.client.force_login(self.user)

    def definition(self, fields):
        return json.dumps({"pages": [{"fields": [{field["name"]: field} for field in fields]}]})

    def record(self, data, deleted=0):
        with patch("apps.projects.tasks.push_formdata_payload_task.delay"), patch("apps.projects.tasks.predict_disease_task.delay"):
            return FormData.objects.create(form=self.form, form_data=data, deleted=deleted, created_at=timezone.now())

    def test_detects_locations_but_not_calculated_id(self):
        self.assertEqual([(f["name"], f["level"]) for f in location_fields(self.form)], [("district", "district"), ("region", "region")])

    def test_normalization_keeps_urban_and_rural_distinct(self):
        self.assertEqual(normalized_location("Morogoro DC", "district"), "morogoro")
        self.assertEqual(normalized_location("Morogoro MC", "district"), "morogoro urban")
        self.assertNotEqual(normalized_location("Morogoro MC", "district"), normalized_location("Morogoro DC", "district"))
        self.assertEqual(normalized_location("Morogoro Region", "region"), "morogoro")

    def test_counts_codes_labels_missing_unmatched_and_deleted(self):
        for value in ["D01", "Morogoro DC", "D02", "D03", ""]:
            self.record({"district": value})
        self.record({"district": "D01"}, deleted=1)
        result = summarize_locations(self.form, location_fields(self.form)[0])
        self.assertEqual((result["total"], result["mapped"], result["missing"], result["unmatched"]), (5, 3, 1, 1))
        _, index = boundary_index("district")
        self.assertEqual(result["counts"][index["morogoro"][0]["shapeID"]], 2)
        self.assertEqual(result["counts"][index["morogoro urban"][0]["shapeID"]], 1)
        self.assertEqual(next(row for row in result["rows"] if row["label"] == "Morogoro DC")["percentage"], 40)

    def test_regions_and_scope(self):
        self.record({"region": "Morogoro Region"})
        other = FormDefinition.objects.create(project=self.project, title="Other form", code=913, form_defn=self.definition(self.fields))
        FormData.objects.bulk_create([FormData(form=other, form_data={"region": "Morogoro Region"}, created_at=timezone.now())])
        result = summarize_locations(self.form, location_fields(self.form)[1])
        self.assertEqual((result["total"], result["mapped"]), (1, 1))

    def test_wilson_interval_and_edge_cases(self):
        lower, upper = wilson_interval(116, 692)
        self.assertAlmostEqual(lower, 14.17, delta=0.02)
        self.assertAlmostEqual(upper, 19.73, delta=0.02)
        self.assertEqual(wilson_interval(0, 0), (None, None))
        self.assertAlmostEqual(wilson_interval(0, 10)[0], 0)
        self.assertAlmostEqual(wilson_interval(10, 10)[1], 100)
        self.assertGreater(wilson_interval(0, 10)[1], 0)
        self.assertLess(wilson_interval(10, 10)[0], 100)

    def test_aliases_share_one_ranked_boundary_and_summary(self):
        for value in ["D01", "Morogoro", "D02", "D03", ""]:
            self.record({"district": value})
        result = summarize_locations(self.form, location_fields(self.form)[0])
        self.assertEqual(len(result["rows"]), 3)
        self.assertEqual(result["mapped_locations"], 2)
        self.assertEqual(result["mapped_percentage"], 60)
        self.assertEqual(result["highest"]["count"], 2)
        self.assertEqual(result["highest"]["percentage"], 40)
        self.assertGreaterEqual(result["axis_max"], max(row["ci_upper"] for row in result["rows"]))
        self.assertTrue(all(row["ci_lower"] <= row["percentage"] <= row["ci_upper"] for row in result["rows"]))

    def test_reference_layout_controls_and_ranking(self):
        self.record({"district": "D01"})
        response = self.client.get(self.url)
        for text in ["Mapped Share", "Districts Represented", "Highest District", "All Tanzania", "Study area", "location-ranking-interval", "95% Wilson"]:
            self.assertContains(response, text)

    def test_prevalence_uses_explicit_denominators_and_excludes_doubtful(self):
        observations = [("D01", "P"), *[("D01", "N")] * 3, *[("D02", "P")] * 3, ("D02", "N"), ("D01", "D"), ("D01", "D"), ("", "P"), ("D03", "N"), ("D01", ""), ("D01", "unknown")]
        for district, outcome in observations:
            self.record({"district": district, "lab_result": outcome})
        mapping = parse_result_mapping({"result_field": "lab_result", "positive": "P", "negative": "N", "doubtful": "D"}, result_fields(self.form))
        result = summarize_locations(self.form, location_fields(self.form)[0], mapping)
        self.assertEqual((result["total"], result["tested"], result["positive"], result["negative"], result["doubtful"], result["excluded"]), (14, 10, 5, 5, 2, 2))
        self.assertEqual(result["pooled_percentage"], 50)
        self.assertEqual((result["mapped"], result["missing"], result["unmatched"]), (8, 1, 1))
        self.assertEqual(result["highest"]["label"], "Morogoro MC")
        self.assertEqual(result["highest"]["percentage"], 75)
        rural = next(row for row in result["rows"] if row["label"] == "Morogoro DC")
        self.assertEqual((rural["count"], rural["positive"], rural["percentage"]), (4, 1, 25))
        self.assertEqual(result["values"][rural["shape_id"]], 25)

    def test_prevalence_zero_positive_is_tested_not_missing(self):
        self.record({"district": "D01", "lab_result": "N"})
        mapping = parse_result_mapping({"result_field": "lab_result", "positive": "P", "negative": "N"}, result_fields(self.form))
        result = summarize_locations(self.form, location_fields(self.form)[0], mapping)
        self.assertEqual(result["pooled_percentage"], 0)
        self.assertEqual(result["mapped_locations"], 1)
        self.assertEqual(result["highest"]["percentage"], 0)
        self.assertEqual(list(result["values"].values()), [0])
        self.assertGreater(result["highest"]["ci_upper"], 0)

    def test_prevalence_mapping_validation(self):
        fields = result_fields(self.form)
        for params in [{}, {"result_field": "lab_result"}, {"result_field": "lab_result", "positive": "P", "negative": "p"}, {"result_field": "lab_result", "positive": "P", "negative": "N", "doubtful": "unexpected"}]:
            with self.assertRaises(ValueError):
                parse_result_mapping(params, fields)

    def test_numeric_result_codes_normalize_equivalent_numbers(self):
        fields = [{"name": "numeric_result", "label": "Result", "numeric": True, "options": []}]
        mapping = parse_result_mapping({"result_field": "numeric_result", "positive": "1", "negative": "0"}, fields)
        self.record({"district": "D01", "numeric_result": 1.0})
        self.record({"district": "D01", "numeric_result": 0})
        self.record({"district": "D01", "numeric_result": "1.000"})
        result = summarize_locations(self.form, location_fields(self.form)[0], mapping)
        self.assertEqual((result["tested"], result["positive"], result["negative"]), (3, 2, 1))
        for positive, negative in [("1", "1.0"), ("NaN", "0"), ("Infinity", "0"), ("1e1001", "0")]:
            with self.assertRaises(ValueError):
                parse_result_mapping({"result_field": "numeric_result", "positive": positive, "negative": negative}, fields)

    def test_prevalence_page_configuration_and_empty_results(self):
        response = self.client.get(self.url, {"mode": "prevalence"})
        self.assertContains(response, "Prevalence analysis is not enabled")
        self.assertNotContains(response, 'id="location-summary-map"')
        self.form.enable_prevalence = True
        self.form.prevalence_config = {"location_field": "district", "result_field": "lab_result", "positive": "P", "negative": "N", "doubtful": "D"}
        self.form.save()
        response = self.client.get(self.url)
        self.assertContains(response, "Pooled Prevalence")
        self.assertContains(response, "No interpretable test results")
        self.assertEqual(response.context["summary"]["pooled_percentage"], None)

    def test_latest_unit_deduplication(self):
        self.record({"district": "D01", "lab_result": "P", "animal_id": "A"})
        self.record({"district": "D02", "lab_result": "N", "animal_id": "A"})
        self.record({"district": "D01", "lab_result": "P", "animal_id": "B"})
        self.record({"district": "D01", "lab_result": "P"})
        mapping = {"field": "lab_result", "label": "Laboratory result", "positive": "p", "negative": "n", "doubtful": "d", "unit_field": "animal_id"}
        result = summarize_locations(self.form, location_fields(self.form)[0], mapping)
        self.assertEqual((result["total"], result["tested"], result["positive"], result["duplicate_units"], result["unit_missing"]), (4, 2, 1, 1, 1))
        self.assertEqual(result["pooled_percentage"], 50)

    def test_page_and_selected_field(self):
        response = self.client.get(self.url, {"field": "region"})
        self.assertContains(response, "Location Summary")
        self.assertContains(response, "mappings/tanzania-regions.geojson")
        self.assertContains(response, "not disease prevalence")
        self.assertNotIn("form_data", response.context["summary"])
        self.assertEqual(self.client.get(self.url, {"field": "not-a-field"}).status_code, 404)

    def test_platform_title_is_not_duplicated_and_filters_share_one_form(self):
        response = self.client.get(self.url, {"mode": "distribution", "field": "region", "measure": "count"})
        html = response.content.decode()
        self.assertEqual(html.count(f"{self.form.title} - Location Summary"), 1)
        self.assertEqual(html.count("<h1"), 1)
        self.assertEqual(response.context["result_configuration"], {"mode": "distribution", "measure": "count"})
        self.assertEqual(response.context["selected_field"]["name"], "region")
        self.assertContains(response, 'name="measure"')
        self.assertContains(response, "Apply filters")
        self.assertContains(response, 'aria-label="Reset filters"')
        self.assertNotContains(response, "Region (Region)")
        self.assertEqual(self.client.get(self.url, {"measure": "invalid"}).status_code, 404)

    def test_prevalence_filters_reset_to_saved_defaults_and_force_percentage(self):
        self.form.enable_prevalence = True
        self.form.prevalence_config = {"location_field": "region", "result_field": "lab_result", "positive": "P", "negative": "N"}
        self.form.save()
        response = self.client.get(self.url, {"mode": "prevalence", "measure": "count"})
        self.assertEqual(response.context["selected_measure"], "percentage")
        reset = self.client.get(self.url)
        self.assertEqual(reset.context["result_configuration"], {"mode": "prevalence", "measure": "percentage"})
        self.assertEqual(reset.context["selected_field"]["name"], "region")

    def test_empty_states(self):
        self.assertContains(self.client.get(self.url), "No submissions yet")
        self.form.form_defn = self.definition([{"name": "age", "type": "integer"}])
        self.form.save(update_fields=["form_defn"])
        self.assertContains(self.client.get(self.url), "no district or region field")

    def test_login_project_and_permission_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        other = get_user_model().objects.create_user("map-nonmember")
        from django.contrib.auth.models import Permission
        permission = Permission.objects.get(codename="view_formdefinition", content_type__app_label="projects")
        other.user_permissions.add(permission)
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        ProjectMember.objects.create(project=self.project, member=other, active=True)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        other.user_permissions.clear()
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_duplicate_boundary_names_are_not_guessed(self):
        self.record({"district": "D01"})
        with patch("apps.projects.location_summary.boundary_index", return_value=("test.geojson", {"morogoro": [{"shapeID": "one"}, {"shapeID": "two"}]})):
            result = summarize_locations(self.form, location_fields(self.form)[0])
        self.assertEqual(result["mapped"], 0)
        self.assertEqual(result["unmatched"], 1)

    def test_production_page_uses_collected_manifest_assets(self):
        storage = {"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"}}
        with tempfile.TemporaryDirectory(prefix="location-map-assets-") as directory:
            with override_settings(DEBUG=False, STATIC_ROOT=directory, STORAGES=storage):
                call_command("collectstatic", interactive=False, verbosity=0)
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                for name in ["css/location_summary.css", "js/surveys/location_summary.js", "mappings/tanzania-districts.geojson"]:
                    self.assertContains(response, staticfiles_storage.url(name))
                    self.assertTrue(staticfiles_storage.exists(staticfiles_storage.stored_name(name)))
                response = self.client.get(self.url, {"field": "region"})
                self.assertContains(response, staticfiles_storage.url("mappings/tanzania-regions.geojson"))
