# apps/projects/services/submission.py
import logging
from dataclasses import dataclass, field

from apps.audit.services import log_event
from apps.projects.models import FormData, FormDefinition
from apps.projects.services.change_forms import apply_change_form
from apps.workflows.models import FormDataWorkflow, WorkflowActionLog
from apps.workflows.services.engine import WorkflowEngine

logger = logging.getLogger(__name__)


@dataclass
class SubmissionEffects:
    instance: FormData
    affected_records: list[FormData] = field(default_factory=list)
    workflow_updates: list[FormDataWorkflow] = field(default_factory=list)
    workflow_logs: list[WorkflowActionLog] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def process_submission(instance: FormData, is_new: bool, user) -> SubmissionEffects:
    """
    Called from FormDataView.create() inside the outer transaction.

    Order matters:
      1. initialize workflow on new submissions
      2. process CHANGE role (clone target, soft-delete old)
      3. process WORKFLOW role (transition form was submitted)
    """
    form_id = instance.form.id if instance.form else None
    form_role = instance.form.form_role if instance.form else "UNKNOWN"
    user_identifier = getattr(user, "username", str(user))

    logger.info(
        "Starting submission processing: UUID=%s, FormID=%s, Role=%s, IsNew=%s, User=%s",
        instance.uuid, form_id, form_role, is_new, user_identifier
    )

    effects = SubmissionEffects(instance=instance)
    engine = WorkflowEngine(instance, user=user)
    
    
    if is_new:
        log_event(
            instance,
            action_type="submission",
            action_code="created",
            action_label="Form submitted",
            description=f"New {form_role} submission.",
            actor=user,
            payload={"submission": {
                "form_id": str(form_id),
                "form_role": form_role,
            }},
        )

    # 1. Initialize workflow on new root/child/workflow/change submissions
    if is_new and engine.is_enabled:
        logger.debug("Initializing workflow for new submission UUID=%s", instance.uuid)
        try:
            wf = engine.initialize()
            if wf is not None:
                effects.workflow_updates.append(wf)
                logger.info("Workflow successfully initialized for UUID=%s, State=%s", instance.uuid, wf.workflow_state)
            else:
                logger.debug("Workflow engine returned None during initialization for UUID=%s", instance.uuid)
        except Exception as exc:
            logger.exception(
                "Workflow init failed for FormData %s: %s", instance.uuid, exc
            )
            effects.errors.append(f"Workflow init failed: {exc}")

    # 2. CHANGE role
    if (
        instance.form
        and instance.form.form_role == FormDefinition.FormRole.CHANGE
    ):
        logger.info("Processing CHANGE-role form for submission UUID=%s", instance.uuid)
        try:
            affected = apply_change_form(instance)
            effects.affected_records.extend(affected)
            logger.info("CHANGE-role processing completed successfully for UUID=%s. Affected count: %d", instance.uuid, len(affected))
        except Exception as exc:
            logger.exception(
                "CHANGE processing failed for FormData %s: %s", instance.uuid, exc
            )
            effects.errors.append(f"Change processing failed: {exc}")
            raise  # rollback the entire submission

    # 3. WORKFLOW role
    if (
        instance.form
        and instance.form.form_role == FormDefinition.FormRole.WORKFLOW
    ):
        logger.info("Processing WORKFLOW-role form for submission UUID=%s", instance.uuid)
        _process_transition_form(instance, user, effects)

    logger.info(
        "Finished processing submission UUID=%s. Errors count: %d, Affected records: %d",
        instance.uuid, len(effects.errors), len(effects.affected_records)
    )
    return effects


def _process_transition_form(instance: FormData, user, effects: SubmissionEffects):
    """A WORKFLOW-role form was submitted; apply the matching transition."""

    # Idempotency guard - if this WORKFLOW form was already processed, return early.
    existing_fd = instance.form_data or {}
    if existing_fd.get("meta__workflow_success") is True:
        logger.info("Idempotency guard triggered: WORKFLOW form UUID=%s was already successfully processed.", instance.uuid)
        target = FormData.objects.filter(uuid=instance.parent_id, deleted=0).first()
        if target:
            effects.affected_records.append(target)
        wf = FormDataWorkflow.objects.filter(form_data=target).first() if target else None
        if wf is not None:
            effects.workflow_updates.append(wf)
        return

    if not instance.parent_id:
        msg = "parent_id is required for WORKFLOW forms."
        logger.warning("WORKFLOW validation failed for UUID=%s: %s", instance.uuid, msg)
        _stamp(instance, "workflow_failed", msg)
        effects.errors.append("parent_id missing")
        return

    target_qs = FormData.objects.filter(deleted=0)
    if instance.form.project_id:
        target_qs = target_qs.filter(form__project_id=instance.form.project_id)
    target = target_qs.filter(uuid=instance.parent_id).first()

    if not target:
        msg = f"Target '{instance.parent_id}' not found or deleted."
        logger.warning("WORKFLOW validation failed for UUID=%s: %s", instance.uuid, msg)
        _stamp(instance, "workflow_failed", msg)
        effects.errors.append("target not found")
        return

    logger.debug("Found workflow target record UUID=%s for transition submission UUID=%s", target.uuid, instance.uuid)

    engine = WorkflowEngine(target, user=user)
    if not engine.is_enabled:
        msg = "Target form has no enabled workflow configuration."
        logger.warning("WORKFLOW validation failed for target UUID=%s: %s", target.uuid, msg)
        _stamp(instance, "workflow_failed", msg)
        effects.errors.append("workflow not configured")
        return

    transition = engine.find_transition_for_form(instance.form)
    if not transition:
        msg = f"No transition configured for form '{instance.form.id}'."
        logger.warning("WORKFLOW lookup failed for form ID=%s on target UUID=%s", instance.form.id, target.uuid)
        _stamp(instance, "workflow_failed", msg)
        effects.errors.append("transition not configured")
        return

    logger.info(
        "Executing workflow transition action '%s' for target UUID=%s via submission UUID=%s",
        transition["action"], target.uuid, instance.uuid
    )

    result = engine.transition(
        action_code=transition["action"],
        transition_form_data=instance,
    )

    if not result.success:
        err_msg = result.error or "Transition failed."
        logger.error("Workflow transition failed for target UUID=%s: %s", target.uuid, err_msg)
        _stamp(instance, "workflow_failed", err_msg)
        effects.errors.append(err_msg)
        return

    state_name = getattr(result.workflow, "workflow_state", "unknown")
    logger.info("Workflow transition successful for target UUID=%s. New state: %s", target.uuid, state_name)

    _stamp(
        instance, "workflow_success",
        f"Transitioned target to '{state_name}'.",
    )
    effects.affected_records.append(target)
    effects.workflow_updates.append(result.workflow)
    if result.log is not None:
        effects.workflow_logs.append(result.log)


def _stamp(instance: FormData, key: str, msg: str):
    logger.debug("Stamping submission UUID=%s with meta__%s = True (Msg: %s)", instance.uuid, key, msg)
    fd = dict(instance.form_data or {})
    fd[f"meta__{key}"] = True
    fd["meta__msg"] = msg
    FormData.objects.filter(pk=instance.pk).update(form_data=fd)
    instance.refresh_from_db(fields=["form_data"])