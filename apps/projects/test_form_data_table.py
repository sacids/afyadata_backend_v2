import json
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .form_data_table import coordinates, display_value, image_url, images_from_value
from .models import FormData, FormDataFile, FormDefinition, Project


class FormDataDisplayTests(SimpleTestCase):
    def test_lists_and_serialized_lists_are_comma_separated(self):
        for value in (["cattle", "goat", "sheep"], '["cattle", "goat", "sheep"]', "['cattle', 'goat', 'sheep']"):
            self.assertEqual(display_value(value), "cattle, goat, sheep")
        self.assertEqual(display_value([0, False, None, ""]), "0, False")
        self.assertEqual(display_value("O'Brien"), "O'Brien")
        self.assertEqual(display_value("[malformed"), "[malformed")
        field = {"is_select_multiple": True, "options": [{"value": "cattle"}, {"value": "goat"}]}
        self.assertEqual(display_value("cattle goat", field), "cattle, goat")
        self.assertEqual(display_value("cattle;goat", field), "cattle, goat")

    def test_gps_formats_use_latitude_longitude_and_keep_zero(self):
        for value in ({"latitude": -6.1234567, "longitude": 37.25, "accuracy": 5}, '{"latitude":-6.1234567,"longitude":37.25}', [-6.1234567, 37.25], "-6.1234567 37.25 0 5", "-6.1234567,37.25", {"type": "Point", "coordinates": [37.25, -6.1234567]}):
            self.assertEqual(coordinates(value), "-6.123457, 37.25")
        self.assertEqual(coordinates({"lat": 0, "lng": 0}), "0, 0")
        for value in ("", {"latitude": 500, "longitude": 37}, [float("inf"), 2], [None, 2], "missing"):
            self.assertIsNone(coordinates(value))

    @override_settings(MEDIA_URL="/media/")
    def test_image_paths_are_resolved_without_duplicate_upload_directories(self):
        for value in ("photo.jpg", "uploads/photo.jpg", "/media/uploads/photo.jpg", "media/uploads/photo.jpg"):
            self.assertEqual(image_url(value), "/media/uploads/photo.jpg")
        self.assertEqual(image_url("uploads/a b.jpg"), "/media/uploads/a%20b.jpg")
        self.assertEqual(image_url("https://example.invalid/photo.png"), "https://example.invalid/photo.png")
        self.assertEqual(images_from_value([{"url": "photo.jpg"}, {"path": "uploads/photo.jpg"}]), ["/media/uploads/photo.jpg"])
        for value in ("javascript:alert(1)", "//example.invalid/a.jpg", "../private.jpg", "uploads/%2e%2e/private.jpg", "https://user:password@example.invalid/a.jpg", "x.svg", "x.html"):
            self.assertIsNone(image_url(value, declared_image=True))


@override_settings(DEBUG=True, MEDIA_URL="/media/")
class FormDataTableTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("table-preview", "table@example.invalid", None)
        self.client.force_login(self.user)
        self.project = Project.objects.create(title="Table tests", access="private")
        fields = {
            "animals": {"name": "animals", "label": "Animals", "type": "select_multiple", "options": [{"name": "cattle", "label": "Cattle"}, {"name": "goat", "label": "Goat"}]},
            "location": {"name": "location", "label": "Location", "type": "geopoint"},
            "photo": {"name": "photo", "label": "Photo", "type": "image"},
            "count": {"name": "count", "label": "Count", "type": "integer"},
        }
        definition = json.dumps({"pages": [{"type": "group", "name": "main", "fields": [fields]}]})
        self.form = FormDefinition.objects.create(project=self.project, title="Farm", code=821, active=1, is_root=True, form_defn=definition)
        self.record = FormData(form=self.form, uuid=str(uuid.uuid4()), title="Example", form_data={"animals": "['cattle', 'goat']", "location": "-6.5 37.8 0 4", "photo": "owner.jpg", "count": 0}, gps='{"latitude": -6.5, "longitude": 37.8}', created_at=timezone.now(), deleted=0)
        FormData.objects.bulk_create([self.record])
        self.url = reverse("projects:form-data", args=[self.form.pk])

    def test_table_formats_values_without_changing_saved_data(self):
        result = self.client.get(self.url).json()
        row = dict(zip(result["column_keys"], result["data"][0]))
        self.assertEqual(row["animals"], "cattle, goat")
        self.assertEqual(row["location"], "-6.5, 37.8")
        self.assertEqual(row["_gps"], "-6.5, 37.8")
        self.assertEqual(row["count"], 0)
        self.assertEqual(row["_response_id"], "")
        photo_index = str(result["column_keys"].index("photo"))
        self.assertEqual(result["images"][self.record.uuid][photo_index], ["/media/uploads/owner.jpg"])
        self.record.refresh_from_db()
        self.assertEqual(self.record.form_data["animals"], "['cattle', 'goat']")

    def test_linked_files_are_shown_in_their_field_or_images_column(self):
        FormDataFile.objects.create(form_data=self.record, file="uploads/linked.jpg", file_type="image", field_name="photo")
        FormDataFile.objects.create(form_data=self.record, file="uploads/extra.jpg", file_type="image")
        FormDataFile.objects.create(form_data=self.record, file="uploads/video.mp4", file_type="video")
        result = self.client.get(self.url).json()
        self.assertIn("_images", result["column_keys"])
        images = result["images"][self.record.uuid]
        self.assertEqual(images[str(result["column_keys"].index("photo"))], ["/media/uploads/owner.jpg", "/media/uploads/linked.jpg"])
        self.assertEqual(images[str(result["column_keys"].index("_images"))], ["/media/uploads/extra.jpg"])
        self.assertEqual(len(result["cols"]), len(result["data"][0]))
        self.assertEqual(result["column_keys"][-2:], ["_gps", "_response_id"])

    def test_table_pages_include_column_picker_and_parent_scope_remains(self):
        page = self.client.get(reverse("projects:data", args=[self.project.pk]))
        self.assertContains(page, 'setTableColumnVisibility')
        self.assertContains(page, 'bx-columns')
        self.assertEqual(self.client.get(self.url, {"parent_id": "different-parent"}).json()["data"], [])
        self.assertEqual(self.client.get(self.url).json()["data"][0][0], self.record.uuid)
