from io import BytesIO
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from .forms import SurveyAddForm, SurveyUpdateForm
from .models import FormData, FormDefinition, Project


@override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class FormPrevalenceSettingsTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.media = override_settings(MEDIA_ROOT=self.directory.name)
        self.media.enable()
        self.addCleanup(self.media.disable)
        self.user = get_user_model().objects.create_superuser("prevalence-admin", "test@example.invalid", None)
        self.project = Project.objects.create(title="Prevalence settings tests")
        self.client.force_login(self.user)

    def upload(self, result_name="lab_result"):
        book = Workbook()
        sheet = book.active
        sheet.title = "survey"
        sheet.append(["type", "name", "label"])
        for row in [["select_one districts", "district", "District"], ["select_one results", result_name, "Laboratory result"], ["text", "animal_id", "Animal ID"]]:
            sheet.append(row)
        choices = book.create_sheet("choices")
        for row in [["list_name", "name", "label"], ["districts", "M", "Morogoro DC"], ["results", "P", "Positive"], ["results", "N", "Negative"], ["results", "D", "Doubtful"]]:
            choices.append(row)
        settings = book.create_sheet("settings")
        settings.append(["form_title", "form_id", "version"])
        settings.append(["Laboratory form", "lab-test", "1"])
        output = BytesIO()
        book.save(output)
        return SimpleUploadedFile("laboratory.xlsx", output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def data(self, enabled=True):
        return {"title": "Laboratory form", "short_title": "Lab", "code": 650, "icon_type": "clipboard", "enable_prevalence": "on" if enabled else "", "prevalence_location_field": "district", "prevalence_result_field": "lab_result", "prevalence_positive": "P", "prevalence_negative": "N", "prevalence_doubtful": "D", "prevalence_unit_field": "animal_id"}

    def create_form(self):
        form = SurveyAddForm(self.data(), {"xlsform": self.upload()}, project=self.project)
        self.assertTrue(form.is_valid(), form.errors)
        instance = form.save(commit=False)
        instance.project = self.project
        instance.save()
        return instance

    def test_create_persists_config_and_parsed_definition(self):
        instance = self.create_form()
        instance.refresh_from_db()
        self.assertTrue(instance.enable_prevalence)
        self.assertEqual(instance.prevalence_config["result_field"], "lab_result")
        self.assertEqual(instance.prevalence_config["positive"], "P")
        self.assertEqual(instance.form_id, "lab-test")
        self.assertIn("lab_result", instance.form_defn)

    def test_disabled_default_and_disabled_values_cleared(self):
        form = SurveyAddForm(self.data(False), {"xlsform": self.upload()}, project=self.project)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save(commit=False).prevalence_config, {})
        instance = self.create_form()
        update = SurveyUpdateForm(self.data(False), instance=instance, project=self.project)
        self.assertTrue(update.is_valid(), update.errors)
        update.save()
        instance.refresh_from_db()
        self.assertFalse(instance.enable_prevalence)
        self.assertEqual(instance.prevalence_config, {})

    def test_edit_without_reupload_preserves_config_and_initial_values(self):
        instance = self.create_form()
        update = SurveyUpdateForm(self.data(), instance=instance, project=self.project)
        self.assertTrue(update.is_valid(), update.errors)
        update.save()
        edit = SurveyUpdateForm(instance=FormDefinition.objects.get(pk=instance.pk), project=self.project)
        self.assertTrue(edit.prevalence_initial["enabled"])
        self.assertEqual(edit.prevalence_initial["positive"], "P")
        self.assertEqual(edit.prevalence_initial["unit_field"], "animal_id")

    def test_invalid_mapping_and_missing_upload_rejected(self):
        for override in [{"prevalence_location_field": "unknown"}, {"prevalence_result_field": "unknown"}, {"prevalence_negative": "p"}, {"prevalence_doubtful": "unknown"}, {"prevalence_positive": ""}, {"prevalence_unit_field": "district"}, {"prevalence_unit_field": "missing"}]:
            form = SurveyAddForm({**self.data(), **override}, {"xlsform": self.upload()}, project=self.project)
            self.assertFalse(form.is_valid())
        self.assertFalse(SurveyAddForm(self.data(False), project=self.project).is_valid())

    def test_replacement_definition_revalidates_saved_mapping_without_writes(self):
        instance = self.create_form()
        update = SurveyUpdateForm(self.data(), {"xlsform": self.upload(result_name="new_result")}, instance=instance, project=self.project)
        self.assertFalse(update.is_valid())
        instance.refresh_from_db()
        self.assertEqual(instance.prevalence_config["result_field"], "lab_result")
        self.assertNotIn("new_result", instance.form_defn)
        valid = SurveyUpdateForm({**self.data(), "prevalence_result_field": "new_result"}, {"xlsform": self.upload(result_name="new_result")}, instance=instance, project=self.project)
        self.assertTrue(valid.is_valid(), valid.errors)
        valid.save()
        instance.refresh_from_db()
        self.assertEqual(instance.prevalence_config["result_field"], "new_result")

    def test_preview_requires_access_and_writes_nothing(self):
        url = reverse("projects:form-prevalence-fields", kwargs={"pk": self.project.pk})
        response = self.client.post(url, {"xlsform": self.upload(), "title": "Preview"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["name"], "lab_result")
        self.assertEqual(FormDefinition.objects.count(), 0)
        self.client.force_login(get_user_model().objects.create_user("no-form-permission"))
        self.assertEqual(self.client.post(url, {"xlsform": self.upload()}).status_code, 403)

    def test_create_and_update_endpoints_and_summary_ignore_url_overrides(self):
        response = self.client.post(reverse("projects:upload-form", kwargs={"pk": self.project.pk}), {**self.data(), "xlsform": self.upload()})
        self.assertContains(response, "Succesfully")
        instance = FormDefinition.objects.get()
        self.assertTrue(instance.enable_prevalence)
        response = self.client.post(reverse("projects:edit-form", kwargs={"pk": instance.pk}), self.data())
        self.assertContains(response, "Succesfully")
        FormData.objects.bulk_create([FormData(form=instance, form_data={"district": "M", "lab_result": "P", "animal_id": "A"}, created_at=instance.created_at)])
        response = self.client.get(reverse("projects:form-data-location-summary", kwargs={"pk": instance.pk}), {"positive": "N", "negative": "P"})
        self.assertEqual(response.context["summary"]["positive"], 1)
        self.assertEqual(response.context["summary"]["pooled_percentage"], 100)
        self.assertNotContains(response, 'name="positive"')

    def test_upload_and_edit_pages_render_checkbox_and_settings(self):
        self.assertContains(self.client.get(reverse("projects:upload-form", kwargs={"pk": self.project.pk})), "Enable prevalence analysis")
        instance = self.create_form()
        response = self.client.get(reverse("projects:edit-form", kwargs={"pk": instance.pk}))
        self.assertContains(response, "Enable prevalence analysis")
        self.assertContains(response, "prevalence_location_field")
        self.assertContains(response, '"positive": "P"')

    def test_malformed_saved_configuration_has_recoverable_error(self):
        instance = self.create_form()
        for malformed in [["invalid"], {"location_field": ["district"]}, {**instance.prevalence_config, "unit_field": []}]:
            FormDefinition.objects.filter(pk=instance.pk).update(prevalence_config=malformed)
            response = self.client.get(reverse("projects:form-data-location-summary", kwargs={"pk": instance.pk}))
            self.assertContains(response, "saved prevalence settings are invalid")
            self.assertNotContains(response, 'id="location-summary-map"')
            self.assertEqual(self.client.get(reverse("projects:edit-form", kwargs={"pk": instance.pk})).status_code, 200)

    def test_preview_access_and_invalid_uploads(self):
        from django.contrib.auth.models import Permission
        outsider = get_user_model().objects.create_user("preview-outsider")
        outsider.user_permissions.add(Permission.objects.get(codename="change_formdefinition", content_type__app_label="projects"))
        url = reverse("projects:form-prevalence-fields", kwargs={"pk": self.project.pk})
        self.client.force_login(outsider)
        self.assertEqual(self.client.post(url, {"xlsform": self.upload()}).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(url, {"xlsform": SimpleUploadedFile("bad.xlsx", b"bad file")}).status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(FormDefinition.objects.count(), 0)

    def test_latest_doubtful_result_does_not_restore_older_positive(self):
        from django.utils import timezone
        from .location_summary import location_fields, summarize_locations
        from .prevalence_settings import saved_prevalence_mapping
        instance = self.create_form()
        FormData.objects.bulk_create([
            FormData(form=instance, form_data={"district": "M", "lab_result": "P", "animal_id": "A"}, created_at=timezone.now()),
            FormData(form=instance, form_data={"district": "M", "lab_result": "D", "animal_id": "A"}, created_at=timezone.now()),
        ])
        result = summarize_locations(instance, location_fields(instance)[0], saved_prevalence_mapping(instance))
        self.assertEqual((result["tested"], result["doubtful"], result["duplicate_units"]), (0, 1, 1))
        self.assertIsNone(result["pooled_percentage"])

    def test_expanded_workbook_limit_is_checked_before_parsing(self):
        from .prevalence_settings import parse_survey_upload
        upload = self.upload()
        with patch("apps.projects.prevalence_settings.zipfile.ZipFile") as archive, patch("apps.projects.prevalence_settings.x2jform.x2jform") as parser:
            archive.return_value.__enter__.return_value.infolist.return_value = [SimpleNamespace(file_size=41 * 1024 * 1024)]
            with self.assertRaisesMessage(ValueError, "expands beyond"):
                parse_survey_upload(upload, "Test")
            parser.assert_not_called()
        self.assertEqual(upload.tell(), 0)
