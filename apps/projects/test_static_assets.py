from pathlib import Path
import tempfile
from unittest.mock import patch

from django.contrib.staticfiles.storage import ManifestStaticFilesStorage
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.utils.autoreload import StatReloader, autoreload_started


class StaticManifestReloadTests(SimpleTestCase):
    def test_collectstatic_manifest_change_restarts_cached_dev_server(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            (source / "css").mkdir(parents=True)
            (source / "css/base.css").write_text("body { color: black; }")
            collected = Path(directory) / "collected"
            with override_settings(
                DEBUG=False, STATIC_ROOT=str(collected), STATICFILES_DIRS=[str(source)],
                STATICFILES_FINDERS=["django.contrib.staticfiles.finders.FileSystemFinder"],
                STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"}},
            ):
                call_command("collectstatic", interactive=False, verbosity=0)
                running_storage = ManifestStaticFilesStorage()
                running_storage.url("css/base.css")
                (source / "css/form_data_table.css").write_text("table { width: 100%; }")
                call_command("collectstatic", interactive=False, verbosity=0)
                with self.assertRaisesMessage(ValueError, "Missing staticfiles manifest entry"):
                    running_storage.url("css/form_data_table.css")

                reloader = StatReloader()
                autoreload_started.send(sender=reloader)
                manifest = collected / "staticfiles.json"
                self.assertIn(manifest, reloader.extra_files)
                with patch.object(reloader, "snapshot_files", side_effect=[[(manifest, 1)], [(manifest, 2)]]), patch("django.utils.autoreload.time.sleep"), patch("django.utils.autoreload.trigger_reload") as restart:
                    ticks = reloader.tick()
                    next(ticks)
                    next(ticks)
                    restart.assert_called_once_with(manifest)

                restarted_storage = ManifestStaticFilesStorage()
                self.assertRegex(restarted_storage.url("css/form_data_table.css"), r"form_data_table\.[a-f0-9]{12}\.css$")
                self.assertTrue(restarted_storage.exists(restarted_storage.stored_name("css/form_data_table.css")))
