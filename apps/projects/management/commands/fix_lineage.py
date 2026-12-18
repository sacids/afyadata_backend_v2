"""
Collapse FormData.original_uuid chains to the lineage ROOT.

Background
----------
Historically `apply_change_form` did:

    new_instance.original_uuid = target.uuid          # BUG: immediate parent

so a chain A ← B ← C ← D produced:

    B.original_uuid = A
    C.original_uuid = B      # wrong
    D.original_uuid = C      # wrong

The corrected code stores the ROOT:

    new_instance.original_uuid = target.original_uuid or target.uuid

which means every record in a lineage shares the same `original_uuid`
(the root's uuid) and a single `InstanceLog.objects.filter(record_uuid=...)`
query returns the whole story.

This command repairs every record created before the fix by walking the
chain and collapsing it to the root. It is idempotent: running it twice
produces zero changes on the second pass.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.projects.models import FormData


class Command(BaseCommand):
    help = (
        "Collapse FormData.original_uuid chains to the lineage root. "
        "Idempotent; safe to run repeatedly."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without writing to the database.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=500,
            help="Records updated per transaction (default: 500).",
        )
        parser.add_argument(
            "--verbose", 
            action="store_true",
            help="Print every record being fixed.",
        )

    def handle(self, *args, **options) -> None:
        dry_run = options["dry_run"]
        batch_size = max(1, options["batch_size"])
        verbose = options["verbose"]

        # ------------------------------------------------------------------
        # Snapshot the (uuid -> original_uuid) map.
        #
        # Memoised resolution below is O(N) if we keep the full map in RAM;
        # ~100 bytes / entry means 1M rows is roughly 100-200 MB, which is
        # acceptable for a one-off maintenance command. For very large
        # deployments, replace this with a chunked iterator and accept
        # O(N log N) or O(N^2) worst-case behaviour.
        # ------------------------------------------------------------------
        all_maps: dict[str, str | None] = dict(
            FormData.objects
            .exclude(uuid__isnull=True)
            .exclude(uuid="")
            .values_list("uuid", "original_uuid")
        )

        cache: dict[str, str | None] = {}
        to_fix: dict[str, str] = {}
        skipped = {"cycle": 0, "missing_parent": 0}

        def resolve(uuid: str, seen: set[str]) -> str | None:
            """Return the lineage root uuid, or None if the chain is broken."""
            if uuid in cache:
                return cache[uuid]
            if uuid in seen:
                skipped["cycle"] += 1
                return None
            seen.add(uuid)

            orig = all_maps.get(uuid)
            if not orig:
                # This record IS the root.
                result: str | None = uuid
            elif orig not in all_maps:
                # Dangling reference: parent row does not exist.
                skipped["missing_parent"] += 1
                result = None
            else:
                result = resolve(orig, seen)

            cache[uuid] = result
            return result

        # Determine every record whose original_uuid does not yet point at root.
        for uuid, original_uuid in all_maps.items():
            if not original_uuid:
                continue
            root = resolve(uuid, set())
            if root and root != original_uuid:
                to_fix[uuid] = root

        self.stdout.write(
            self.style.MIGRATE_HEADING(
                f"Scanned {len(all_maps)} FormData records. "
                f"To fix: {len(to_fix)}. "
                f"Skipped: cycles={skipped['cycle']}, "
                f"missing_parent={skipped['missing_parent']}."
            )
        )

        if not to_fix:
            self.stdout.write(self.style.SUCCESS("Lineage already clean."))
            return

        if dry_run:
            if verbose:
                for uuid, new_root in to_fix.items():
                    self.stdout.write(
                        f"  WOULD FIX  uuid={uuid}  "
                        f"orig:{all_maps[uuid]} -> {new_root}"
                    )
            self.stdout.write(
                self.style.WARNING(
                    f"DRY RUN — would update {len(to_fix)} records. "
                    f"Re-run without --dry-run to apply."
                )
            )
            return

        # ------------------------------------------------------------------
        # Apply in batches, each in its own transaction. Idempotent, so a
        # crash mid-way is fully recoverable by re-running.
        # ------------------------------------------------------------------
        items = list(to_fix.items())
        updated = 0
        warnings = 0

        for i in range(0, len(items), batch_size):
            batch = items[i : i + batch_size]
            with transaction.atomic():
                for uuid, new_root in batch:
                    # .update() bypasses auto_now -> updated_at is not bumped.
                    count = FormData.objects.filter(uuid=uuid).update(
                        original_uuid=new_root
                    )
                    if count == 0:
                        warnings += 1
                        self.stderr.write(
                            self.style.WARNING(
                                f"  WARN: uuid={uuid} disappeared mid-run"
                            )
                        )
                        continue
                    if count > 1:
                        warnings += 1
                        self.stderr.write(
                            self.style.WARNING(
                                f"  WARN: duplicate FormData.uuid={uuid} "
                                f"({count} rows updated)"
                            )
                        )
                    updated += count
                    if verbose:
                        self.stdout.write(
                            f"  FIXED  uuid={uuid}  "
                            f"orig:{all_maps[uuid]} -> {new_root}"
                        )

            self.stdout.write(
                f"  Applied {min(i + batch_size, len(items))}/{len(items)}"
            )

        summary = f"Done. Updated {updated} FormData.original_uuid values."
        if warnings:
            summary += f" ({warnings} warning(s) — see above)"
        self.stdout.write(self.style.SUCCESS(summary))