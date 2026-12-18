# apps/audit/models.py
import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone


class InstanceLog(models.Model):
    """
    Generic activity log for a FormData lineage.

    Keyed by `record_uuid` (the lineage root) so that history survives clones
    produced by CHANGE-role submissions. Individual rows still carry the exact
    FormData instance and uuid present at the time of the event.
    """

    ACTION_TYPES = (
        ("submission",     "Submission"),
        ("workflow",       "Workflow"),
        ("change_request", "Change Request"),
        ("edit",           "Edit"),
        ("delete",         "Delete"),
        ("assignment",     "Assignment"),
        ("system",         "System"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # --- Lineage anchor (stable across clones) ---
    record_uuid = models.CharField(
        max_length=100, db_index=True,
        help_text="Root FormData uuid — the lineage anchor.",
    )
    # --- The exact instance at time of event ---
    instance_uuid = models.CharField(
        max_length=100, db_index=True, null=True, blank=True,
    )
    form_data = models.ForeignKey(
        "projects.FormData",
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name="instance_logs",
    )

    # --- Project scope (denormalised for cheap filters) ---
    project_id = models.UUIDField(null=True, blank=True, db_index=True)

    # --- Actor ---
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name="instance_logs",
    )
    actor_name = models.CharField(max_length=255, blank=True, default="")

    # --- What happened ---
    action_type = models.CharField(max_length=30, choices=ACTION_TYPES, db_index=True)
    action_code = models.CharField(max_length=100, db_index=True)
    action_label = models.CharField(max_length=255, blank=True)
    description = models.TextField(blank=True)

    # --- Flexible payload ---
    # Convention (documented in docstring, not enforced):
    # {
    #   "workflow": { "from": "...", "to": "...", "action": "...",
    #                 "transition_form_uuid": "..." },
    #   "change":   { "change_request_uuid": "...", "new_instance_uuid": "...",
    #                 "changed_keys": ["species", "count"] },
    #   "submission": { "form_id": "...", "form_role": "ROOT|CHILD|..." },
    # }
    payload = models.JSONField(default=dict, blank=True)

    # --- Optional link back to legacy WorkflowActionLog ---
    workflow_action_log = models.OneToOneField(
        "workflows.WorkflowActionLog",
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name="instance_log",
    )

    #created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "ad_instance_logs"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["record_uuid", "-created_at"]),
            models.Index(fields=["project_id", "-created_at"]),
            models.Index(fields=["action_type", "-created_at"]),
            models.Index(fields=["instance_uuid", "-created_at"]),
        ]
        verbose_name = "Instance Log"
     

    def __str__(self):
        return f"{self.record_uuid} · {self.action_type}:{self.action_code}"
    
    
