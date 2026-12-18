# apps/workflows/services/engine.py
from __future__ import annotations
import json
import logging
from dataclasses import dataclass

from django.db import transaction

from apps.projects.models import FormData  # noqa: F401 – used for type hints only
from apps.workflows.models import (
    FormDataWorkflow,
    WorkflowActionLog,
    WorkflowState,
)
from apps.audit.services import log_event
logger = logging.getLogger(__name__)


@dataclass
class TransitionResult:
    success: bool
    workflow: FormDataWorkflow | None = None
    log: WorkflowActionLog | None = None
    error: str | None = None


class WorkflowEngine:
    """
    Server-side authority for the FormDataWorkflow lifecycle.

    Every transition MUST go through this class. No other code path
    writes `FormDataWorkflow.workflow_state` or creates `WorkflowActionLog`
    rows.
    """

    def __init__(self, form_data, user=None):
        self.form_data = form_data
        self.user = user
        self._config = self._load_config()

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------
    def _load_config(self) -> dict:
        if not self.form_data.form:
            return {}
        raw = self.form_data.form.form_defn
        if not raw:
            return {}
        try:
            defn = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return {}
        wf = (defn or {}).get("workflow") or {}
        return wf if wf.get("enabled") else {}

    @property
    def is_enabled(self) -> bool:
        return bool(self._config)

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------
    def initialize(self) -> FormDataWorkflow | None:
        """
        Create the initial FormDataWorkflow row if the form has workflow config
        and no runtime row exists yet. Idempotent.
        """
        if not self.is_enabled:
            return None

        existing = FormDataWorkflow.objects.filter(form_data=self.form_data).first()
        if existing:
            return existing

        initial = next(
            (s for s in self._config.get("states", []) if s.get("initial") is True),
            None,
        )
        if not initial:
            logger.error(
                "Workflow for form %s has no initial state defined", self.form_data.form_id
            )
            return None

        return FormDataWorkflow.objects.create(
            form_data=self.form_data,
            workflow_state=initial["code"],
            is_closed=bool(initial.get("final", False)),
            metadata={
                "action": "initialize",
                "label": initial.get("label", initial["code"]),
                "icon_name": initial.get(
                    "icon", "MaterialCommunityIcons:star-four-points-circle"
                ),
                "icon_color": initial.get("color", "#78A083"),
                "initialized_by": self.user.username if self.user else "system",
            },
        )

    # ------------------------------------------------------------------
    # Lookup
    # ------------------------------------------------------------------
    def find_transition_by_action(self, action_code: str) -> dict | None:
        for t in self._config.get("transitions", []):
            if t.get("action") == action_code:
                return t
        return None

    def find_transition_for_form(self, form) -> dict | None:
        if not form:
            return None
        form_id_str = str(form.id)
        for t in self._config.get("transitions", []):
            if str(t.get("transition_form_id") or "") == form_id_str:
                return t
        return None

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def _validate(self, transition: dict) -> tuple[bool, str | None]:
        wf = FormDataWorkflow.objects.filter(form_data=self.form_data).first()
        if not wf:
            return False, "No active workflow on target record."
        if wf.is_closed:
            return False, "Workflow is already closed."

        allowed_from = transition.get("from") or []
        if allowed_from and wf.workflow_state not in allowed_from:
            return False, (
                f"Transition '{transition.get('action')}' not allowed "
                f"from '{wf.workflow_state}'."
            )

        group_names = transition.get("groups") or []
        if group_names and self.user is not None and not self.user.is_superuser:
            user_groups = set(self.user.groups.values_list("name", flat=True))
            if not (user_groups & set(group_names)):
                return False, f"User must be in one of: {', '.join(group_names)}"

        return True, None

    # ------------------------------------------------------------------
    # Transition
    # ------------------------------------------------------------------
    @transaction.atomic
    def transition(
        self,
        action_code: str,
        transition_form_data: FormData | None = None,
    ) -> TransitionResult:
        transition = self.find_transition_by_action(action_code)
        if not transition:
            return TransitionResult(
                success=False, error=f"Unknown action '{action_code}'"
            )

        ok, error = self._validate(transition)
        if not ok:
            return TransitionResult(success=False, error=error)

        wf = (
            FormDataWorkflow.objects.select_for_update()
            .get(form_data=self.form_data)
        )
        from_state = wf.workflow_state
        to_state = transition["to"]

        wf.workflow_state = to_state
        wf.metadata = {
            "action": transition["action"],
            "label": transition.get("label", to_state),
            "icon_name": transition.get("icon_name"),
            "icon_color": transition.get("icon_color"),
            "updated_by": self.user.username if self.user else "system",
        }
        state_meta = next(
            (s for s in self._config.get("states", []) if s.get("code") == to_state),
            None,
        )
        if state_meta is not None:
            wf.is_closed = bool(state_meta.get("final", False))
        wf.save(
            update_fields=["workflow_state", "metadata", "is_closed", "updated_at"]
        )

        # Try to resolve WorkflowDefinition and WorkflowState FKs (may not exist
        # for JSON-only workflows).
        workflow_definition = None
        try:
            workflow_definition = self.form_data.form.workflow
        except Exception:
            workflow_definition = None

        from_state_obj = None
        to_state_obj = None
        if workflow_definition is not None:
            from_state_obj = WorkflowState.objects.filter(
                workflow=workflow_definition, code=from_state
            ).first()
            to_state_obj = WorkflowState.objects.filter(
                workflow=workflow_definition, code=to_state
            ).first()

        log = WorkflowActionLog.objects.create(
            workflow=workflow_definition,
            from_state=from_state_obj,
            to_state=to_state_obj,
            action_by=self.user,
            action_name=transition["action"],
            transition_form_data=transition_form_data,
            metadata={
                "from_code": from_state,
                "to_code": to_state,
                "label": transition.get("label", to_state),
                "allow_offline": transition.get("allow_offline", True),
            },
        )
        
        log_event(
            self.form_data,                                  
            action_type="workflow",
            action_code=transition["action"],
            action_label=transition.get("label", to_state),
            description=f"Workflow moved from '{from_state}' to '{to_state}'.",
            actor=self.user,
            payload={
                "workflow": {
                    "from": from_state,
                    "to": to_state,
                    "action": transition["action"],
                    "allow_offline": transition.get("allow_offline", True),
                    "transition_form_uuid": (
                        transition_form_data.uuid if transition_form_data else None
                    ),
                }
            },
            workflow_action_log=log,
        )

        return TransitionResult(success=True, workflow=wf, log=log)