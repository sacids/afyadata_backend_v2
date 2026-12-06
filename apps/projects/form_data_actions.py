import json

from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views import View

from .models import FormData
from .web_form_service import related_child_forms


def valid_submission_id(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 100 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


class FormDataDeleteView(LoginRequiredMixin, PermissionRequiredMixin, View):
    permission_required = "projects.delete_formdata"
    http_method_names = ["post", "options"]

    def post(self, request, pk):
        from .views import get_accessible_survey_or_404

        try:
            form = get_accessible_survey_or_404(request.user, pk)
        except ValidationError as exc:
            raise Http404("Form not found") from exc
        try:
            payload = json.loads(request.body)
        except (ValueError, UnicodeError):
            return JsonResponse({"error": "Choose the submissions to delete."}, status=400)
        ids = payload.get("ids") if isinstance(payload, dict) else None
        if not isinstance(ids, list) or not 1 <= len(ids) <= 1000 or not all(valid_submission_id(value) for value in ids):
            return JsonResponse({"error": "Select between 1 and 1,000 submissions."}, status=400)
        ids = list(dict.fromkeys(ids))
        queryset = FormData.objects.filter(form=form, deleted=0, uuid__in=ids)
        if "parent_id" in payload:
            parent_id = payload["parent_id"]
            if not valid_submission_id(parent_id):
                return JsonResponse({"error": "Invalid parent submission."}, status=400)
            parents = list(FormData.objects.select_related("form").filter(uuid=parent_id, form__project=form.project, deleted=0)[:2])
            if len(parents) != 1 or not related_child_forms(parents[0].form).filter(pk=form.pk).exists():
                return JsonResponse({"error": "Parent submission not found for this form."}, status=404)
            queryset = queryset.filter(parent_id=parent_id)
        with transaction.atomic():
            records = list(queryset.select_for_update().values("pk", "uuid"))
            if len(records) != len(ids) or {record["uuid"] for record in records} != set(ids):
                return JsonResponse({"error": "One or more submissions are missing, ambiguous, or outside this form and parent. Nothing was deleted."}, status=409)
            if FormData.objects.filter(form__project=form.project, deleted=0, parent_id__in=ids).exists():
                return JsonResponse({"error": "Some submissions still have child submissions. Delete their child submissions first. Nothing was deleted."}, status=409)
            now = timezone.now()
            FormData.objects.filter(pk__in=[record["pk"] for record in records]).update(
                deleted=1, updated_at=now, last_updated_at=now,
                updated_by=request.user, last_updated_by=request.user, synced=0,
            )
        return JsonResponse({"deleted_count": len(records)})
