# apps/workflows/views.py
import logging


import json

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import get_object_or_404, redirect
from django.db import transaction
from apps.projects.models import FormDefinition, FormData
from .models import WorkflowDefinition



from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from apps.workflows.models import FormDataWorkflow, WorkflowActionLog
from apps.workflows.serializers import (
    FormDataWorkflowSyncSerializer,
    WorkflowActionLogSyncSerializer,
)
from apps.workflows.services.engine import WorkflowEngine

logger = logging.getLogger(__name__)





@staff_member_required
@transaction.atomic
def generate_workflow_json(request, form_definition_id):
    """
    Generates workflow JSON from workflow models
    and injects it into form_defn.workflow
    """

    form_definition = get_object_or_404(
        FormDefinition,
        id=form_definition_id
    )

    workflow = get_object_or_404(
        WorkflowDefinition.objects.prefetch_related(
            "states",
            "transitions__groups",
            "transitions__from_state",
            "transitions__to_state",
        ),
        form_definition=form_definition
    )

    # -----------------------------
    # Existing Form JSON
    # -----------------------------
    try:
        form_json = json.loads(form_definition.form_defn or "{}")
    except json.JSONDecodeError:
        messages.error(
            request,
            "Invalid form_defn JSON"
        )
        return redirect(request.META.get("HTTP_REFERER"))

    # -----------------------------
    # Build States
    # -----------------------------
    states = []

    for state in workflow.states.all().order_by("sort_order"):

        states.append({
            "code": state.code,
            "label": state.name,
            "description": state.description,
            "initial": state.is_initial,
            "final": state.is_final,
            "color": state.color,
            "icon": state.icon,
            "sort_order": state.sort_order,
        })

    # -----------------------------
    # Build Transitions
    # -----------------------------
    transitions = []

    for transition in workflow.transitions.filter(
        is_active=True
    ):

        transitions.append({
            "action": transition.action_code,
            "label": transition.action_name,
            "icon_name": transition.icon_name,
            "icon_color": transition.icon_color,

            "from": list(
                transition.from_state.values_list(
                    "code",
                    flat=True
                )
            ),

            "to": transition.to_state.code,

            "groups": list(
                transition.groups.values_list(
                    "name",
                    flat=True
                )
            ),

            "transition_form_id": str(transition.transition_form.id) if transition.transition_form else None,

            "allow_offline": transition.allow_offline,

            "description": transition.description,
        })

    # -----------------------------
    # Build Workflow JSON
    # -----------------------------
    workflow_json = {
        "enabled": True,

        "code": workflow.code,

        "name": workflow.name,

        "description": workflow.description,

        "states": states,

        "transitions": transitions,
    }
    
    print("Generated Workflow JSON:", json.dumps(workflow_json, indent=2))

    # -----------------------------
    # Attach To Form JSON
    # -----------------------------
    form_json["workflow"] = workflow_json

    # Save back
    form_definition.form_defn = json.dumps(
        form_json,
        indent=2
    )

    form_definition.save(
        update_fields=[
            "form_defn",
            "updated_at",
        ]
    )

    messages.success(
        request,
        f"Workflow JSON generated for '{form_definition.title}'"
    )

    return redirect(
        request.META.get("HTTP_REFERER")
    )
    
    
    
    
    
    
    

class StandardResultsSetPagination(PageNumberPagination):
    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 1000


class WorkflowSyncViewSet(viewsets.ModelViewSet):
    """
    GET  → downsync (unchanged)
    POST → legacy upsync shim, now routed through WorkflowEngine.
    """

    queryset = FormDataWorkflow.objects.all().order_by("updated_at")
    serializer_class = FormDataWorkflowSyncSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        queryset = FormDataWorkflow.objects.all().order_by("updated_at")
        project_id = self.request.query_params.get("project_id")
        last_update = self.request.query_params.get("last_update")
        if project_id:
            queryset = queryset.filter(form_data__form__project_id=project_id)
        if last_update:
            queryset = queryset.filter(updated_at__gt=last_update)
        return queryset

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        """
        Legacy bulk-upsync shim.

        Accepts the old payload `{project_id, workflows, logs}` but does NOT
        blindly overwrite state. For each workflow item, it looks up the
        requested `workflow_state` and, if different from the current state,
        attempts a matching transition through the engine.

        Returns per-item results so the mobile app can surface failures.
        """
        data = request.data or {}
        workflows_data = data.get("workflows", []) or []
        results = []

        for item in workflows_data:
            form_data_uuid = item.get("form_data_uuid")
            desired_state = item.get("workflow_state")
            item_result = {
                "form_data_uuid": form_data_uuid,
                "success": False,
                "error": None,
                "workflow": None,
            }

            try:
                target = FormData.objects.filter(uuid=form_data_uuid, deleted=0).first()
                if not target:
                    item_result["error"] = "Target not found"
                    results.append(item_result)
                    continue

                engine = WorkflowEngine(target, user=request.user)

                # Already in the desired state? no-op.
                current = engine.current_state()
                if current == desired_state:
                    item_result["success"] = True
                    results.append(item_result)
                    continue

                # Find a transition that lands on the desired state and is
                # valid from the current state.
                match = next(
                    (
                        t
                        for t in engine._config.get("transitions", [])
                        if t.get("to") == desired_state
                        and (not t.get("from") or current in t.get("from"))
                    ),
                    None,
                )
                if not match:
                    item_result["error"] = (
                        f"No transition to '{desired_state}' from '{current}'"
                    )
                    results.append(item_result)
                    continue

                outcome = engine.transition(match["action"])
                if not outcome.success:
                    item_result["error"] = outcome.error
                else:
                    item_result["success"] = True
                    item_result["workflow"] = FormDataWorkflowSyncSerializer(
                        outcome.workflow
                    ).data
            except Exception as exc:
                logger.exception("Legacy workflow upsync failed for %s", form_data_uuid)
                item_result["error"] = str(exc)

            results.append(item_result)

        return Response(
            {"status": "success", "results": results},
            status=status.HTTP_200_OK,
        )


class WorkflowTransitionViewSet(viewsets.GenericViewSet):
    """
    POST /workflow-transitions/
    For transitions that do NOT require a form.

    Body:
      { "form_data_uuid": "...", "action_code": "approve" }

    Response:
      { "success": true, "data": { workflow_updates, workflow_logs, errors } }
    """

    def create(self, request, *args, **kwargs):
        form_data_uuid = (request.data or {}).get("form_data_uuid")
        action_code = (request.data or {}).get("action_code")

        if not form_data_uuid or not action_code:
            return Response(
                {
                    "success": False,
                    "message": "form_data_uuid and action_code are required",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        target = FormData.objects.filter(uuid=form_data_uuid, deleted=0).first()
        if not target:
            return Response(
                {"success": False, "message": "Target not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        with transaction.atomic():
            engine = WorkflowEngine(target, user=request.user)
            result = engine.transition(action_code=action_code)

        if not result.success:
            return Response(
                {"success": False, "message": result.error},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "success": True,
                "data": {
                    "workflow_updates": [
                        FormDataWorkflowSyncSerializer(result.workflow).data
                    ],
                    "workflow_logs": (
                        [WorkflowActionLogSyncSerializer(result.log).data]
                        if result.log
                        else []
                    ),
                    "errors": [],
                },
            },
            status=status.HTTP_200_OK,
        )