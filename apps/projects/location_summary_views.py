"""Location reports with saved defaults and URL-based display filters."""

from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.core.exceptions import ValidationError
from django.http import Http404
from django.urls import reverse
from django.views.generic import TemplateView

from .location_summary import location_fields, summarize_locations
from .prevalence_settings import saved_prevalence_mapping


class FormLocationSummaryView(LoginRequiredMixin, PermissionRequiredMixin, TemplateView):
    template_name = "surveys/location_summary.html"
    permission_required = "projects.view_formdefinition"

    def get_context_data(self, **kwargs):
        from .views import get_accessible_survey_or_404

        context = super().get_context_data(**kwargs)
        try:
            form = get_accessible_survey_or_404(self.request.user, self.kwargs["pk"])
        except ValidationError as exc:
            raise Http404("Form not found") from exc
        fields = location_fields(form)
        saved_config = form.prevalence_config if isinstance(form.prevalence_config, dict) else {}
        preferred_field = saved_config.get("location_field") if form.enable_prevalence else None
        selected_name = self.request.GET.get("field") or (preferred_field if isinstance(preferred_field, str) else None)
        field = next((item for item in fields if item["name"] == selected_name), None) if selected_name else next(iter(fields), None)
        if selected_name and not field:
            if self.request.GET.get("field"):
                raise Http404("Location field not found")
            field = next(iter(fields), None)
        mode = self.request.GET.get("mode", "prevalence" if form.enable_prevalence else "distribution")
        if mode not in {"distribution", "prevalence"}:
            raise Http404("Analysis mode not found")
        measure = self.request.GET.get("measure", "percentage")
        if measure not in {"percentage", "count"}:
            raise Http404("Measure not found")
        if mode == "prevalence":
            measure = "percentage"
        mapping, configuration_error = None, ""
        if mode == "prevalence":
            try:
                mapping = saved_prevalence_mapping(form)
            except ValueError as exc:
                configuration_error = str(exc)
        summary = summarize_locations(form, field, mapping) if field and not configuration_error else None
        context.update({
            "title": f"{form.title} - Location Summary", "form": form,
            "location_fields": fields, "selected_field": field, "summary": summary,
            "analysis_mode": mode, "configuration_error": configuration_error,
            "result_configuration": {"mode": mode, "measure": measure},
            "selected_measure": measure,
            "can_configure_prevalence": self.request.user.has_perm("projects.change_formdefinition"),
            "breadcrumbs": [
                {"name": "Projects", "url": reverse("projects:lists")},
                {"name": form.project.title, "url": reverse("projects:data", kwargs={"pk": form.project_id})},
                {"name": "Location Summary", "url": ""},
            ],
        })
        return context
