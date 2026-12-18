# apps/audit/services.py
from __future__ import annotations
import logging
from typing import Any

from apps.audit.models import InstanceLog

logger = logging.getLogger(__name__)


def log_event(
    form_data,
    *,
    action_type: str,
    action_code: str,
    action_label: str = "",
    description: str = "",
    actor=None,
    payload: dict[str, Any] | None = None,
    workflow_action_log=None,
) -> InstanceLog | None:
    """
    Create one InstanceLog row keyed by the form_data lineage.

    Safe to call inside an open transaction; on failure to resolve a lineage
    uuid the log is skipped (and a warning raised) rather than aborting the
    business operation.
    """
    if form_data is None:
        logger.warning("log_event called with no form_data for %s:%s", action_type, action_code)
        return None

    record_uuid = form_data.original_uuid or form_data.uuid
    if not record_uuid:
        logger.warning(
            "Cannot determine lineage for FormData pk=%s", form_data.pk
        )
        return None

    return InstanceLog.objects.create(
        record_uuid=record_uuid,
        instance_uuid=form_data.uuid,
        form_data=form_data,
        project_id=(
            form_data.form.project_id
            if getattr(form_data, "form_id", None) and form_data.form.project_id
            else None
        ),
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        actor_name=getattr(actor, "username", "") or "",
        action_type=action_type,
        action_code=action_code,
        action_label=action_label or action_code,
        description=description,
        payload=payload or {},
        workflow_action_log=workflow_action_log,
    )