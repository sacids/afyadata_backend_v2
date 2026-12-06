from pathlib import Path

from django.conf import settings
from django.dispatch import receiver
from django.utils.autoreload import autoreload_started


@receiver(autoreload_started, dispatch_uid="projects.watch_static_manifest")
def watch_static_manifest(sender, **kwargs):
    # A running manifest storage and WhiteNoise keep asset indexes in memory.
    if settings.STATIC_ROOT:
        sender.extra_files.add(Path(settings.STATIC_ROOT) / "staticfiles.json")
