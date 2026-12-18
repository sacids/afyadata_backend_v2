# apps/projects/services/change_forms.py
import uuid
import logging

from django.utils import timezone

from apps.projects.lookup_utils import _LookupEvaluator
from apps.projects.models import FormData, FormDefinition
from apps.audit.services import log_event

logger = logging.getLogger(__name__)


def apply_change_form(instance: FormData) -> list[FormData]:
    """
    Processes a CHANGE-role form submission.

    Returns the list of FormData records whose state was modified:
        [target (now deleted=1), clone (new record), instance (tagged)]
    """
    logger.info("Starting apply_change_form for submission UUID=%s", instance.uuid)

    if not instance.form or instance.form.form_role != FormDefinition.FormRole.CHANGE:
        logger.warning(
            "Invalid form or role for apply_change_form: UUID=%s, FormID=%s",
            instance.uuid, getattr(instance.form, "id", None)
        )
        return []

    form_data = dict(instance.form_data or {})
    tag_prefix = str(
        form_data.get("meta__tag_prefix")
        or form_data.get("tag_prefix")
        or "change"
    ).strip().lower().replace(" ", "_")

    def fail(msg: str) -> list[FormData]:
        logger.warning("CHANGE form UUID=%s failed: %s", instance.uuid, msg)
        form_data["meta__tag"] = f"{tag_prefix}_failed"
        form_data["meta__msg"] = msg
        FormData.objects.filter(pk=instance.pk).update(form_data=form_data)
        instance.refresh_from_db(fields=["form_data"])
        return [instance]

    if not instance.parent_id:
        return fail("Parent ID (target instance UUID) is missing.")

    base_query = FormData.objects.filter(deleted=0)
    if instance.form.project_id:
        base_query = base_query.filter(form__project_id=instance.form.project_id)

    target = base_query.filter(uuid=instance.parent_id).first()
    if not target:
        return fail(f"Target record with UUID '{instance.parent_id}' not found.")

    logger.debug("Found target record UUID=%s to be changed/cloned by change form UUID=%s", target.uuid, instance.uuid)

    # Evaluate any [lookup(...)] expressions in the incoming payload
    logger.debug("Evaluating lookup expressions for change submission UUID=%s", instance.uuid)
    evaluated = _LookupEvaluator(base_query, logger=logger).evaluate(
        dict(instance.form_data or {})
    )
    logger.debug("Lookup evaluations complete. Evaluated keys: %s", list(evaluated.keys()))

    # Clone the target
    new_instance = FormData.objects.get(pk=target.pk)
    new_instance.pk = None
    new_instance.id = None
    new_instance.uuid = str(uuid.uuid4())
    new_instance.original_uuid = target.original_uuid
    new_instance.created_at = timezone.now()
    new_instance.created_by = instance.created_by or target.created_by
    new_instance.deleted = 0

    # Soft-delete the original
    target.deleted = 1
    target.save(update_fields=["deleted", "updated_at"])
    logger.info("Soft-deleted target record UUID=%s", target.uuid)

    # Apply the evaluated changes to the clone
    updated_form_data = dict(target.form_data or {})
    for key, value in evaluated.items():
        if key.startswith("meta__") or key == "tag_prefix":
            continue
        if key.startswith("form_data__"):
            updated_form_data[key[len("form_data__"):]] = value
        elif hasattr(new_instance, key):
            setattr(new_instance, key, value)

    new_instance.form_data = updated_form_data
    new_instance.save()
    logger.info("Created new cloned record UUID=%s from target UUID=%s", new_instance.uuid, target.uuid)
    
    changed_keys = [
        k for k in evaluated.keys()
        if not k.startswith("meta__") and k != "tag_prefix"
    ]
    
    log_event(
        target,
        action_type="change_request",
        action_code="superseded",
        action_label="Superseded by change request",
        description=f"Record replaced by clone {new_instance.uuid}.",
        actor=instance.created_by,
        payload={"change": {
            "role": "target",
            "change_request_uuid": instance.uuid,
            "new_instance_uuid": new_instance.uuid,
            "changed_keys": changed_keys,
        }},
    )

    # 2. On the new clone
    log_event(
        new_instance,
        action_type="change_request",
        action_code="clone_created",
        action_label="Created via change request",
        description=f"Cloned from {target.uuid} via change request {instance.uuid}.",
        actor=instance.created_by,
        payload={"change": {
            "role": "clone",
            "change_request_uuid": instance.uuid,
            "previous_instance_uuid": target.uuid,
            "changed_keys": changed_keys,
        }},
    )

    # 3. On the change request record itself (separate lineage)
    log_event(
        instance,
        action_type="change_request",
        action_code="processed",
        action_label="Change request processed",
        description=form_data.get("meta__msg", ""),
        actor=instance.created_by,
        payload={"change": {
            "role": "change_request",
            "target_uuid": target.uuid,
            "new_instance_uuid": new_instance.uuid,
            "success": True,
        }},
    )


    # Tag the change request record itself
    form_data["meta__tag"] = f"{tag_prefix}_success"
    form_data["meta__msg"] = (
        f"Successfully updated target version {target.uuid}."
    )
    FormData.objects.filter(pk=instance.pk).update(form_data=form_data)
    instance.refresh_from_db(fields=["form_data"])

    logger.info(
        "CHANGE form %s successfully cloned target %s into %s",
        instance.uuid, target.uuid, new_instance.uuid,
    )

    return [target, new_instance, instance]