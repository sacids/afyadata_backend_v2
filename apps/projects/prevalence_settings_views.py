"""Read-only XLSForm field previews for prevalence configuration."""

import json

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, JsonResponse
from django.views import View

from .models import FormDefinition
from .prevalence_settings import parse_survey_upload, prevalence_field_options


class PrevalenceFieldsPreviewView(LoginRequiredMixin, View):
    def post(self, request, pk):
        from .views import get_accessible_project_or_404

        if not (request.user.has_perm("projects.add_formdefinition") or request.user.has_perm("projects.change_formdefinition")):
            raise PermissionDenied
        try:
            project = get_accessible_project_or_404(request.user, pk)
        except ValidationError as exc:
            raise Http404("Project not found") from exc
        upload = request.FILES.get("xlsform")
        if not upload:
            return JsonResponse({"error": "Choose an XLSForm file."}, status=400)
        try:
            definition = parse_survey_upload(upload, request.POST.get("title", "")[:100])
            candidate = FormDefinition(project=project, form_defn=json.dumps(definition))
            return JsonResponse(prevalence_field_options(candidate))
        except Exception:
            return JsonResponse({"error": "The XLSForm could not be read. Check the survey, choices and settings sheets."}, status=400)
