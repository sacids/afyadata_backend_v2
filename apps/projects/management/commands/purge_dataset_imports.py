from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.projects.models import FormDataImportBatch


class Command(BaseCommand):
    help = "Delete unconfirmed dataset uploads older than 24 hours; retain completed import audits."

    def handle(self, *args, **options):
        batches = FormDataImportBatch.objects.filter(
            completed_at__isnull=True,
            created_at__lt=timezone.now() - timedelta(hours=24),
        )
        count = batches.count()
        batches.delete()
        self.stdout.write(f"Removed {count} expired dataset uploads.")
