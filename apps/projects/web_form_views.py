from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View

from apps.accounts.utils import is_admin_user

from .models import FormData, FormDefinition, ProjectMember
from .web_form_service import WebFormDefinitionService, parent_submission_for, related_child_forms


def requires_parent(form):
    return not form.is_root or form.form_role != FormDefinition.FormRole.ROOT


def parent_option(instance):
    data = getattr(instance, "form_data", None)
    data = data if isinstance(data, dict) else {}
    name = next((
        data[key].strip() for key in ("name", "owner_name", "full_name", "title")
        if isinstance(data.get(key), str) and data[key].strip()
    ), str(instance.uuid))
    return {
        "uuid": instance.uuid,
        "label": f"{instance.form.title} / {name}",
        "form": instance.form.title,
    }


class WebFormParentOptionsView(View):
    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def get(self, request, pk):
        form = get_accessible_web_form_or_404(request.user, pk)
        parents = [
            candidate.pk
            for candidate in FormDefinition.objects.filter(project_id=form.project_id, active=1)
            if form.code in {
                int(code.strip()) for code in (candidate.children or "").split(",")
                if code.strip().isdigit()
            }
        ]
        records = FormData.objects.select_related("form").filter(form_id__in=parents, deleted=0)
        term = request.GET.get("q", "").strip()[:200]
        if term:
            records = records.filter(Q(title__icontains=term) | Q(uuid__icontains=term) | Q(form_data__icontains=term))
        try:
            page = min(100000, max(1, int(request.GET.get("page", 1))))
        except ValueError:
            page = 1
        offset = (page - 1) * 25
        results = list(records.order_by("-created_at", "-pk")[offset:offset + 26])
        return JsonResponse({"results": [parent_option(record) for record in results[:25]], "has_more": len(results) > 25, "page": page})


def get_accessible_web_form_or_404(user, pk):
    form = FormDefinition.objects.select_related("project").filter(pk=pk, active=1).first()
    if not form:
        raise Http404("Form not found")
    if is_admin_user(user):
        return form
    if ProjectMember.objects.filter(project=form.project, member=user, active=True).exists():
        return form
    raise Http404("Form not found")


def get_accessible_web_form_data_or_404(user, data_id):
    instance = FormData.objects.select_related("form", "form__project").filter(
        uuid=data_id,
        deleted=0,
    ).first()
    if not instance:
        raise Http404("Form data not found")
    get_accessible_web_form_or_404(user, instance.form_id)
    return instance


class WebFormFillView(View):
    template_name = "surveys/web_fill.html"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def get_parent_instance(self, request, form):
        parent_id = request.GET.get("parent_id") or (request.POST.get("_web_parent_id") if request.method == "POST" else None)
        if not parent_id:
            return None
        parent = get_accessible_web_form_data_or_404(request.user, parent_id)
        if not related_child_forms(parent.form).filter(pk=form.pk, active=1).exists():
            raise Http404("This form is not related to the parent submission")
        return parent

    def get_context(self, request, form, service, errors=None, bound_data=None, instance=None, parent_instance=None):
        pages = service.pages(bound_data=bound_data, errors=errors)
        calculations = service.calculation_plan()
        first_error_page = 0
        for page in pages:
            if page["has_errors"]:
                first_error_page = page["index"]
                break

        return {
            "title": form.title,
            "project": form.project,
            "form": form,
            "instance": instance,
            "parent_instance": parent_instance,
            "parent_required": requires_parent(form),
            "parent_locked": bool(request.GET.get("parent_id") or instance),
            "parent_config": {"url": reverse("projects:form-fill-parents", kwargs={"pk": form.pk}), "selected": parent_option(parent_instance) if parent_instance else None},
            "dataset_url": reverse("projects:data", kwargs={"pk": form.project.pk}) + f"?form_id={form.pk}",
            "import_url": reverse("projects:form-data-import", kwargs={"pk": form.pk}) + (f"?parent_id={parent_instance.uuid}" if parent_instance else ""),
            "is_edit": instance is not None,
            "pages": pages,
            "calculations": calculations,
            "choice_filters": service.choice_filters(),
            "calculation_errors": [
                (errors or {})[item["name"]] for item in calculations
                if item["name"] in (errors or {})
            ],
            "first_error_page": first_error_page,
            "page_count": len(pages),
            "errors": errors or {},
            "messages": [
                message for message in messages.get_messages(request)
                if request.method != "GET" or message.level != messages.SUCCESS
            ],
            "breadcrumbs": [
                {"name": "Dashboard", "url": reverse("dashboard:summaries")},
                {"name": "Projects Directory", "url": reverse("projects:lists")},
                {"name": form.project.title, "url": reverse("projects:forms", kwargs={"pk": form.project.pk})},
                {"name": form.title, "url": "#"},
            ],
        }

    def get(self, request, pk):
        form = get_accessible_web_form_or_404(request.user, pk)
        parent = self.get_parent_instance(request, form)
        service = WebFormDefinitionService(form, user=request.user)
        return render(request, self.template_name, self.get_context(request, form, service, parent_instance=parent))

    def post(self, request, pk):
        form = get_accessible_web_form_or_404(request.user, pk)
        parent = self.get_parent_instance(request, form)
        service = WebFormDefinitionService(form, user=request.user)
        if requires_parent(form) and parent is None:
            instance, errors = None, {"_web_parent_id": "Select a parent record to link this submission."}
        else:
            instance, errors = service.validate_and_save(request.POST, request.FILES, parent_instance=parent)
        if errors:
            messages.error(request, "Please correct the highlighted fields.")
            return render(
                request,
                self.template_name,
                self.get_context(
                    request,
                    form,
                    service,
                    errors=errors,
                    bound_data=request.POST,
                    parent_instance=parent,
                ),
                status=400,
            )

        messages.success(request, "Form submitted successfully.")
        return redirect("projects:form-data-instance", data_id=instance.uuid)


class WebFormDataUpdateView(View):
    template_name = "surveys/web_fill.html"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def get_context(self, request, instance, service, errors=None, bound_data=None):
        form = instance.form
        data = bound_data if bound_data is not None else instance.form_data
        context = WebFormFillView().get_context(
            request,
            form,
            service,
            errors=errors,
            bound_data=data,
            instance=instance,
            parent_instance=parent_submission_for(instance),
        )
        context["title"] = f"Edit {form.title}"
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse("projects:lists")},
            {"name": form.project.title, "url": reverse("projects:forms", kwargs={"pk": form.project.pk})},
            {"name": form.title, "url": reverse("projects:form-data", kwargs={"pk": form.pk})},
            {"name": "Edit submission", "url": "#"},
        ]
        return context

    def get(self, request, data_id):
        instance = get_accessible_web_form_data_or_404(request.user, data_id)
        service = WebFormDefinitionService(instance.form, user=request.user)
        return render(request, self.template_name, self.get_context(request, instance, service))

    def post(self, request, data_id):
        instance = get_accessible_web_form_data_or_404(request.user, data_id)
        service = WebFormDefinitionService(instance.form, user=request.user)
        updated_instance, errors = service.validate_and_update(instance, request.POST, request.FILES)
        if errors:
            messages.error(request, "Please correct the highlighted fields.")
            return render(
                request,
                self.template_name,
                self.get_context(
                    request,
                    instance,
                    service,
                    errors=errors,
                    bound_data=request.POST,
                ),
                status=400,
            )

        messages.success(request, "Form data updated successfully.")
        return redirect("projects:form-data-instance", data_id=updated_instance.uuid)
