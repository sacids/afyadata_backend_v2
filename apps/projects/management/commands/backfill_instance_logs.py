"""
Backfill InstanceLog rows from existing FormData and WorkflowActionLog data.

Three independent, idempotent phases:

  1. Submissions    — one log per FormData record        (submission:created)
  2. Workflow       — one log per WorkflowActionLog row  (workflow:<action>)
  3. Change requests — up to 3 logs per successful CHANGE-role submission:
        processed     on the CR record itself
        superseded    on the target record
        clone_created on the new record (the clone)

Idempotency:
    - Submissions: (instance_uuid, action_type='submission', action_code='created')
    - Workflow:    legacy_workflow_log_id == str(WorkflowActionLog.pk)
    - Changes:     (instance_uuid, action_type='change_request', action_code=<code>)

All checks are preloaded into Python sets at the start of each phase, so
there's no per-row existence query. Use --dry-run first.
"""

from __future__ import annotations

import logging
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.audit.models import InstanceLog
from apps.projects.models import FormData
from apps.workflows.models import WorkflowActionLog


logger = logging.getLogger(__name__)


def _lineage_root(fd: FormData) -> str:
    return fd.original_uuid or fd.uuid


def _cr_succeeded(cr: FormData) -> bool:
    """CHANGE-role submission succeeded if apply_change_form set meta__tag ending in _success."""
    data = cr.form_data or {}
    tag = str(data.get("meta__tag") or "")
    return tag.endswith("_success")


class Command(BaseCommand):
    help = (
        "Backfill InstanceLog rows from existing FormData / WorkflowActionLog "
        "data. Idempotent — safe to run multiple times."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Report what would be created without writing anything.",
        )
        parser.add_argument(
            "--project", type=str, default=None,
            help="Limit to a single project UUID.",
        )
        parser.add_argument(
            "--since", type=str, default=None,
            help=(
                "ISO datetime; only source rows with created_at >= this are "
                "processed. Useful for incremental backfills."
            ),
        )
        parser.add_argument(
            "--skip-submissions", action="store_true",
            help="Skip phase 1 (submission:created logs).",
        )
        parser.add_argument(
            "--skip-workflow", action="store_true",
            help="Skip phase 2 (workflow:* logs from WorkflowActionLog).",
        )
        parser.add_argument(
            "--skip-changes", action="store_true",
            help="Skip phase 3 (change_request:* logs).",
        )
        parser.add_argument(
            "--verbose",  action="store_true",
            help="Print one line per record processed.",
        )

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    def handle(self, *args, **options):
        self._dry_run = options["dry_run"]
        self._project = options["project"]
        self._since = (
            parse_datetime(options["since"]) if options["since"] else None
        )
        self._verbose = options["verbose"]

        if self._since is not None:
            from django.utils import timezone as _tz
            if _tz.is_naive(self._since):
                self._since = _tz.make_aware(
                    self._since, _tz.get_current_timezone()
                )

        self.stdout.write(self.style.MIGRATE_HEADING(
            f"InstanceLog backfill "
            f"(dry_run={self._dry_run}, project={self._project or 'ALL'}, "
            f"since={self._since or 'ALL'})"
        ))

        totals = {"created": 0, "skipped": 0, "warnings": 0}

        if not options["skip_submissions"]:
            self.stdout.write("\n[1/3] Submissions")
            c, s = self._backfill_submissions()
            totals["created"] += c
            totals["skipped"] += s
            self.stdout.write(f"     created={c}  skipped={s}")

        if not options["skip_workflow"]:
            self.stdout.write("\n[2/3] Workflow transitions")
            c, s = self._backfill_workflow()
            totals["created"] += c
            totals["skipped"] += s
            self.stdout.write(f"     created={c}  skipped={s}")

        if not options["skip_changes"]:
            self.stdout.write("\n[3/3] Change requests")
            c, s, w = self._backfill_change_requests()
            totals["created"] += c
            totals["skipped"] += s
            totals["warnings"] += w
            self.stdout.write(f"     created={c}  skipped={s}  warnings={w}")

        self.stdout.write(self.style.SUCCESS(
            f"\nDone. Created={totals['created']} "
            f"Skipped={totals['skipped']} "
            f"Warnings={totals['warnings']}"
        ))
        if self._dry_run:
            self.stdout.write(self.style.WARNING(
                "Dry run — nothing written. Re-run without --dry-run to apply."
            ))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _write_log(self, historical_ts, **kwargs) -> InstanceLog | None:
        """
        Create one InstanceLog with a backdated created_at.

        auto_now_add on the field stamps now() in .create(), so we follow up
        with an explicit UPDATE. Two queries per row — fine for typical
        volumes; switch the field to default=timezone.now to halve that.
        """
        if self._dry_run:
            return None
        log = InstanceLog.objects.create(**kwargs)
        InstanceLog.objects.filter(pk=log.pk).update(created_at=historical_ts)
        return log

    def _filter_qs(self, qs, date_field: str):
        if self._project:
            qs = qs.filter(**{"form__project_id": self._project})
        if self._since:
            qs = qs.filter(**{f"{date_field}__gte": self._since})
        return qs

    # ------------------------------------------------------------------
    # Phase 1 — submissions
    # ------------------------------------------------------------------
    def _backfill_submissions(self) -> tuple[int, int]:
        existing_uuids = set(
            InstanceLog.objects.filter(
                action_type="submission",
                action_code="created",
            ).values_list("instance_uuid", flat=True)
        )

        qs = self._filter_qs(
            FormData.objects.select_related("form", "created_by"),
            date_field="created_at",
        ).order_by("created_at")

        created = skipped = 0

        for fd in qs.iterator(chunk_size=500):
            if fd.uuid in existing_uuids:
                skipped += 1
                continue

            form_role = (
                fd.form.form_role if fd.form_id else None
            )

            if self._dry_run:
                created += 1
                if self._verbose:
                    self.stdout.write(
                        f"   WOULD  sub  uuid={fd.uuid}  role={form_role}"
                    )
                continue

            self._write_log(
                historical_ts=fd.created_at,
                record_uuid=_lineage_root(fd),
                instance_uuid=fd.uuid,
                form_data=fd,
                project_id=fd.form.project_id if fd.form_id else None,
                actor=fd.created_by,
                actor_name=getattr(fd.created_by, "username", "") or "",
                action_type="submission",
                action_code="created",
                action_label="Form submitted",
                description=f"New {form_role or 'unknown'} submission.",
                payload={
                    "submission": {
                        "form_id": str(fd.form_id),
                        "form_role": form_role,
                    }
                },
            )
            existing_uuids.add(fd.uuid)
            created += 1

            if self._verbose:
                self.stdout.write(f"   + sub  uuid={fd.uuid}  role={form_role}")

        return created, skipped

    # ------------------------------------------------------------------
    # Phase 2 — workflow transitions
    # ------------------------------------------------------------------
    def _backfill_workflow1(self) -> tuple[int, int]:
        existing_wal_ids = set(
            InstanceLog.objects.filter(
                legacy_workflow_log_id__isnull=False,
            ).values_list("legacy_workflow_log_id", flat=True)
        )

        qs = WorkflowActionLog.objects.select_related(
            "transition_form_data",
            "transition_form_data__form",
            "action_by",
        )
        if self._project:
            qs = qs.filter(
                transition_form_data__form__project_id=self._project
            )
        if self._since:
            qs = qs.filter(created_at__gte=self._since)
        qs = qs.order_by("created_at")

        created = skipped = 0

        for wal in qs.iterator(chunk_size=500):
            wal_key = str(wal.pk)
            if wal_key in existing_wal_ids:
                skipped += 1
                continue

            # Resolve the target record. WAL.transition_form_data is the
            # WORKFLOW-role form submission whose parent_id is the target
            # FormData's uuid.
            target = None
            if wal.transition_form_data_id and wal.transition_form_data.parent_id:
                target = (
                    FormData.objects
                    .select_related("form")
                    .filter(uuid=wal.transition_form_data.parent_id)
                    .first()
                )

            if target is None:
                # Cannot resolve target — direct transitions (no form) leave
                # transition_form_data=None; we can't attribute them to a
                # specific FormData without an explicit link. Skip.
                skipped += 1
                continue

            md = wal.metadata or {}

            if self._dry_run:
                created += 1
                if self._verbose:
                    self.stdout.write(
                        f"   WOULD  wf   target={target.uuid}  "
                        f"action={wal.action_name}"
                    )
                continue

            self._write_log(
                historical_ts=wal.created_at,
                record_uuid=_lineage_root(target),
                instance_uuid=target.uuid,
                form_data=target,
                project_id=target.form.project_id if target.form_id else None,
                actor=wal.action_by,
                actor_name=getattr(wal.action_by, "username", "") or "",
                action_type="workflow",
                action_code=wal.action_name,
                action_label=md.get("label", wal.action_name),
                description=(
                    f"Workflow moved from '{md.get('from_code', '?')}' "
                    f"to '{md.get('to_code', '?')}'."
                ),
                payload={
                    "workflow": {
                        "from": md.get("from_code"),
                        "to": md.get("to_code"),
                        "action": wal.action_name,
                        "allow_offline": md.get("allow_offline", True),
                        "transition_form_uuid": (
                            wal.transition_form_data.uuid
                            if wal.transition_form_data_id else None
                        ),
                    }
                },
                legacy_workflow_log_id=wal_key,
            )
            existing_wal_ids.add(wal_key)
            created += 1

            if self._verbose:
                self.stdout.write(
                    f"   + wf   target={target.uuid}  action={wal.action_name}"
                )

        return created, skipped


        # ------------------------------------------------------------------
    
    # Phase 2 — workflow transitions
    # ------------------------------------------------------------------
    def _backfill_workflow(self) -> tuple[int, int]:
        # Idempotency: any existing InstanceLog already pointing at a
        # WorkflowActionLog row is skipped. Uses the raw FK id column so we
        # don't pay a JOIN just to build the skip set.
        existing_wal_ids = set(
            InstanceLog.objects
            .filter(workflow_action_log_id__isnull=False)
            .values_list("workflow_action_log_id", flat=True)
        )

        qs = WorkflowActionLog.objects.select_related(
            "transition_form_data",
            "transition_form_data__form",
            "action_by",
        )
        if self._project:
            qs = qs.filter(
                transition_form_data__form__project_id=self._project
            )
        if self._since:
            qs = qs.filter(created_at__gte=self._since)
        qs = qs.order_by("created_at")

        created = skipped = 0

        for wal in qs.iterator(chunk_size=500):
            # w_al.pk is whatever WorkflowActionLog's PK type is (int or
            # UUID). Comparing directly against the FK id column keeps types
            # aligned without string-casting.
            if wal.pk in existing_wal_ids:
                skipped += 1
                continue

            target = None
            if wal.transition_form_data_id and wal.transition_form_data.parent_id:
                target = (
                    FormData.objects
                    .select_related("form")
                    .filter(uuid=wal.transition_form_data.parent_id)
                    .first()
                )

            if target is None:
                skipped += 1
                continue

            md = wal.metadata or {}

            if self._dry_run:
                created += 1
                if self._verbose:
                    self.stdout.write(
                        f"   WOULD  wf   target={target.uuid}  "
                        f"action={wal.action_name}"
                    )
                continue

            self._write_log(
                historical_ts=wal.created_at,
                record_uuid=_lineage_root(target),
                instance_uuid=target.uuid,
                form_data=target,
                project_id=target.form.project_id if target.form_id else None,
                actor=wal.action_by,
                actor_name=getattr(wal.action_by, "username", "") or "",
                action_type="workflow",
                action_code=wal.action_name,
                action_label=md.get("label", wal.action_name),
                description=(
                    f"Workflow moved from '{md.get('from_code', '?')}' "
                    f"to '{md.get('to_code', '?')}'."
                ),
                payload={
                    "workflow": {
                        "from": md.get("from_code"),
                        "to": md.get("to_code"),
                        "action": wal.action_name,
                        "allow_offline": md.get("allow_offline", True),
                        "transition_form_uuid": (
                            wal.transition_form_data.uuid
                            if wal.transition_form_data_id else None
                        ),
                    }
                },
                workflow_action_log=wal,   # ← FK, not legacy_workflow_log_id=…
            )
            existing_wal_ids.add(wal.pk)
            created += 1

            if self._verbose:
                self.stdout.write(
                    f"   + wf   target={target.uuid}  action={wal.action_name}"
                )

        return created, skipped
    # ------------------------------------------------------------------
    # Phase 3 — change requests
    # ------------------------------------------------------------------
    def _backfill_change_requests(self) -> tuple[int, int, int]:
        # Preload existing change-request log keys, one set per action_code.
        existing_by_code = {}
        for code in ("processed", "failed", "superseded", "clone_created"):
            existing_by_code[code] = set(
                InstanceLog.objects.filter(
                    action_type="change_request",
                    action_code=code,
                ).values_list("instance_uuid", flat=True)
            )

        # All CHANGE-role submissions with a parent_id (the target uuid)
        change_forms = (
            FormData.objects
            .filter(form__form_role="CHANGE")
            .exclude(parent_id__isnull=True)
            .exclude(parent_id="")
            .select_related("form", "created_by")
        )
        if self._project:
            change_forms = change_forms.filter(
                form__project_id=self._project
            )
        if self._since:
            change_forms = change_forms.filter(
                created_at__gte=self._since
            )
        change_forms = change_forms.order_by("created_at")

        # Group change requests by the lineage root of their target
        lineage_crs: dict[str, list[tuple[FormData, FormData]]] = defaultdict(list)

        for cr in change_forms.iterator(chunk_size=500):
            target = (
                FormData.objects
                .select_related("form")
                .filter(uuid=cr.parent_id)
                .first()
            )
            if target is None:
                # Target was hard-deleted; can't reconstruct. Skip.
                continue
            lineage_root = _lineage_root(target)
            lineage_crs[lineage_root].append((cr, target))

        created = skipped = warnings = 0

        for lineage_root, cr_list in lineage_crs.items():
            cr_list.sort(key=lambda x: x[0].created_at)

            # Every clone in the lineage, chronological.
            clones = list(
                FormData.objects
                .select_related("form")
                .filter(original_uuid=lineage_root)
                .order_by("created_at")
            )

            successful = [(cr, tgt) for cr, tgt in cr_list if _cr_succeeded(cr)]
            failed = [(cr, tgt) for cr, tgt in cr_list if not _cr_succeeded(cr)]

            if len(successful) != len(clones):
                warnings += 1
                self.stderr.write(self.style.WARNING(
                    f"Lineage {lineage_root}: {len(successful)} successful "
                    f"CRs but {len(clones)} clones — pairing may be partial."
                ))

            # Pair successful CRs ↔ clones, both chronological.
            # Any surplus on either side is left unpaired rather than
            # cross-linked to a wrong record.
            pairs = list(zip(successful, clones))

            for (cr, target), clone in pairs:
                c, s, w = self._emit_change_pair(cr, target, clone, existing_by_code)
                created += c
                skipped += s
                warnings += w

            for cr, target in failed:
                c, s, w = self._emit_change_failure(cr, target, existing_by_code)
                created += c
                skipped += s
                warnings += w

        return created, skipped, warnings

    def _emit_change_pair(
        self,
        cr: FormData,
        target: FormData,
        clone: FormData,
        existing_by_code: dict[str, set],
    ) -> tuple[int, int, int]:
        """Emit the 3 logs for a successful change request."""
        created = skipped = 0
        cr_data = cr.form_data or {}
        msg = cr_data.get("meta__msg", "")

        # (a) processed — on the CR record itself
        if cr.uuid in existing_by_code["processed"]:
            skipped += 1
        elif not self._dry_run:
            self._write_log(
                historical_ts=cr.created_at,
                record_uuid=_lineage_root(cr),
                instance_uuid=cr.uuid,
                form_data=cr,
                project_id=cr.form.project_id if cr.form_id else None,
                actor=cr.created_by,
                actor_name=getattr(cr.created_by, "username", "") or "",
                action_type="change_request",
                action_code="processed",
                action_label="Change request processed",
                description=msg,
                payload={"change": {
                    "role": "change_request",
                    "change_request_uuid": cr.uuid,
                    "target_uuid": target.uuid,
                    "new_instance_uuid": clone.uuid,
                    "success": True,
                }},
            )
            existing_by_code["processed"].add(cr.uuid)
            created += 1
            if self._verbose:
                self.stdout.write(
                    f"   + cr:processed  cr={cr.uuid}  target={target.uuid}"
                )
        else:
            created += 1

        # (b) superseded — on the target
        if target.uuid in existing_by_code["superseded"]:
            skipped += 1
        elif not self._dry_run:
            self._write_log(
                historical_ts=cr.created_at,
                record_uuid=_lineage_root(target),
                instance_uuid=target.uuid,
                form_data=target,
                project_id=target.form.project_id if target.form_id else None,
                actor=cr.created_by,
                actor_name=getattr(cr.created_by, "username", "") or "",
                action_type="change_request",
                action_code="superseded",
                action_label="Superseded by change request",
                description=f"Record replaced by clone {clone.uuid}.",
                payload={"change": {
                    "role": "target",
                    "change_request_uuid": cr.uuid,
                    "new_instance_uuid": clone.uuid,
                    "success": True,
                }},
            )
            existing_by_code["superseded"].add(target.uuid)
            created += 1
            if self._verbose:
                self.stdout.write(
                    f"   + cr:superseded target={target.uuid}  clone={clone.uuid}"
                )
        else:
            created += 1

        # (c) clone_created — on the clone
        if clone.uuid in existing_by_code["clone_created"]:
            skipped += 1
        elif not self._dry_run:
            self._write_log(
                historical_ts=cr.created_at,
                record_uuid=_lineage_root(clone),
                instance_uuid=clone.uuid,
                form_data=clone,
                project_id=clone.form.project_id if clone.form_id else None,
                actor=cr.created_by,
                actor_name=getattr(cr.created_by, "username", "") or "",
                action_type="change_request",
                action_code="clone_created",
                action_label="Created via change request",
                description=(
                    f"Cloned from {target.uuid} via change request {cr.uuid}."
                ),
                payload={"change": {
                    "role": "clone",
                    "change_request_uuid": cr.uuid,
                    "previous_instance_uuid": target.uuid,
                    "success": True,
                }},
            )
            existing_by_code["clone_created"].add(clone.uuid)
            created += 1
            if self._verbose:
                self.stdout.write(
                    f"   + cr:clone_created clone={clone.uuid}  from={target.uuid}"
                )
        else:
            created += 1

        return created, skipped, 0

    def _emit_change_failure(
        self,
        cr: FormData,
        target: FormData,
        existing_by_code: dict[str, set],
    ) -> tuple[int, int, int]:
        created = skipped = 0
        cr_data = cr.form_data or {}
        msg = cr_data.get("meta__msg", "")

        if cr.uuid in existing_by_code["failed"]:
            skipped += 1
        elif not self._dry_run:
            self._write_log(
                historical_ts=cr.created_at,
                record_uuid=_lineage_root(cr),
                instance_uuid=cr.uuid,
                form_data=cr,
                project_id=cr.form.project_id if cr.form_id else None,
                actor=cr.created_by,
                actor_name=getattr(cr.created_by, "username", "") or "",
                action_type="change_request",
                action_code="failed",
                action_label="Change request failed",
                description=msg or "Change request could not be applied.",
                payload={"change": {
                    "role": "change_request",
                    "change_request_uuid": cr.uuid,
                    "target_uuid": target.uuid,
                    "success": False,
                    "message": msg,
                }},
            )
            existing_by_code["failed"].add(cr.uuid)
            created += 1
            if self._verbose:
                self.stdout.write(
                    f"   + cr:failed  cr={cr.uuid}  target={target.uuid}"
                )
        else:
            created += 1

        return created, skipped, 0