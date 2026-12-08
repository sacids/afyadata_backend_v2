import json
import logging
import random
import string
import csv
import uuid
from urllib.parse import urlencode
from datetime import datetime
from datetime import datetime, date
from django.core.serializers.json import DjangoJSONEncoder
from django.contrib.sites.shortcuts import get_current_site
from django.shortcuts import get_object_or_404, render, redirect
from django.http import HttpResponseRedirect
from django.urls import reverse_lazy
from django.views import generic
from django.http import JsonResponse, Http404
from django.utils.decorators import method_decorator
from django.contrib.auth.decorators import login_required
from django.contrib.auth.decorators import permission_required
from django.contrib.auth.mixins import PermissionRequiredMixin
from django.shortcuts import render
from django.contrib import messages
from django.conf import settings
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from django.db import transaction
from django.contrib.auth.models import Group
from django.db.models import Q, OuterRef, Subquery


from django.contrib.auth import get_user_model
User = get_user_model()

from django.db.models import Count, Sum, Avg, Max, Min
from django.db.models.functions import Cast, TruncMonth, TruncYear
from django.db.models import FloatField, IntegerField

from django.db.models.fields.json import KeyTextTransform
from datetime import date, datetime
from django.http import JsonResponse, HttpResponse
from . import x2jform
from . import utils
from .web_form_service import WebFormDefinitionService, parent_submission_for, related_child_forms
from .data_export import export_rows
from .form_data_table import coordinates, display_value, images_from_value, structured_value

from .models import Project, ProjectMember, FormDefinition, FormData
from .forms import *
from apps.ohkr.models import ClinicalSign, FormReaction, OHKRScore, ReactionAction
from apps.esb.models import FormPayloadConfig
from apps.accounts.utils import is_admin_user
from apps.chat.models import Conversation, Message
from apps.workflows.models import FormDataWorkflow, WorkflowActionLog


from django.urls import reverse
from django.views.generic import DetailView
from django.views import View

ASSIGNABLE_MEMBER_ROLE_ALIASES = {
    "epi_official": [
        "epi official",
        "epiofficial",
        "epi_official",
        "epi-official",
        "epi officer",
        "epi_officer",
        "surveillance officer",
        "field officer",
        "epi",
    ],
    "chw": [
        "chw",
        "community health worker",
        "communityhealthworker",
        "community_health_worker",
        "community health volunteer",
        "communityhealthvolunteer",
        "health worker",
        "health volunteer",
    ],
}
EXCLUDED_ASSIGNABLE_ROLE_KEYWORDS = ("admin", "superuser", "super user", "manager", "system")


def _normalize_role_name(value):
    return "".join(ch.lower() for ch in (value or "") if ch.isalnum())


NORMALIZED_ASSIGNABLE_ROLE_ALIASES = [
    _normalize_role_name(alias)
    for aliases in ASSIGNABLE_MEMBER_ROLE_ALIASES.values()
    for alias in aliases
]
NORMALIZED_EXCLUDED_ASSIGNABLE_ROLE_KEYWORDS = [
    _normalize_role_name(keyword) for keyword in EXCLUDED_ASSIGNABLE_ROLE_KEYWORDS
]


def _looks_like_assignable_role(group_name):
    normalized_group_name = _normalize_role_name(group_name)
    return any(alias in normalized_group_name for alias in NORMALIZED_ASSIGNABLE_ROLE_ALIASES)


def build_assignable_member_sections(project):
    assigned_member_ids = set(
        ProjectMember.objects.filter(
            project=project, active=True, member__isnull=False
        ).values_list("member_id", flat=True)
    )

    groups_with_users = (
        Group.objects.filter(user__isnull=False)
        .distinct()
        .order_by("name")
    )
    role_groups = [group for group in groups_with_users if _looks_like_assignable_role(group.name)]

    if not role_groups:
        role_groups = [
            group
            for group in groups_with_users
            if not any(
                excluded in _normalize_role_name(group.name)
                for excluded in NORMALIZED_EXCLUDED_ASSIGNABLE_ROLE_KEYWORDS
            )
        ]

    role_group_ids = {group.id for group in role_groups}
    eligible_users = (
        User.objects.filter(Q(groups__in=role_groups) | Q(pk__in=assigned_member_ids))
        .distinct()
        .prefetch_related("groups", "profile")
        .order_by("first_name", "last_name", "username")
    )

    sections = [
        {
            "key": str(group.id),
            "label": group.name,
            "group_id": group.id,
            "users": [],
        }
        for group in role_groups
    ]
    section_by_group_id = {section["group_id"]: section for section in sections}

    used_user_ids = set()
    for user in eligible_users:
        matching_groups = [group for group in user.groups.all() if group.id in role_group_ids]
        if not matching_groups and user.id in assigned_member_ids:
            matching_groups = [Group(id=0, name="Assigned Members")]
        matching_role_names = [group.name for group in matching_groups]
        if not matching_groups or user.id in used_user_ids:
            continue

        primary_group = matching_groups[0]
        if primary_group.id not in section_by_group_id:
            section_by_group_id[primary_group.id] = {
                "key": str(primary_group.id),
                "label": primary_group.name,
                "group_id": primary_group.id,
                "users": [],
            }
            sections.append(section_by_group_id[primary_group.id])
        section_by_group_id[primary_group.id]["users"].append(
            {
                "user": user,
                "full_name": user.get_full_name() or user.username,
                "phone": getattr(getattr(user, "profile", None), "phone", None) or "No phone",
                "email": user.email or "No email provided",
                "roles": matching_role_names,
                "assigned": user.id in assigned_member_ids,
                "search_text": " ".join(
                    [
                        user.get_full_name() or "",
                        user.username or "",
                        user.email or "",
                        " ".join(matching_role_names),
                    ]
                ).strip().lower(),
            }
        )
        used_user_ids.add(user.id)

    populated_sections = [section for section in sections if section["users"]]
    populated_sections.sort(key=lambda section: (section["label"] != "Assigned Members", section["label"].lower()))

    return {
        "sections": populated_sections,
        "assigned_member_ids": [str(member_id) for member_id in assigned_member_ids],
        "eligible_user_ids": [user.id for user in eligible_users],
    }


def get_accessible_project_or_404(user, pk):
    project = get_object_or_404(Project, pk=pk)
    if is_admin_user(user):
        return project
    if ProjectMember.objects.filter(project=project, member=user, active=True).exists():
        return project
    raise Http404("Project not found")


def get_accessible_survey_or_404(user, pk):
    survey = get_object_or_404(FormDefinition, pk=pk)
    get_accessible_project_or_404(user, survey.project.pk)
    return survey


def build_project_directory_links(user):
    links = {"Project Directory": reverse_lazy("projects:lists")}
    if user.has_perm("projects.add_project"):
        links["Create Project"] = reverse_lazy("projects:create")
    return links


def build_project_workspace_links(user, project_pk):
    links = {
        "Members": reverse_lazy("projects:members", kwargs={"pk": project_pk}),
        "Forms": reverse_lazy("projects:forms", kwargs={"pk": project_pk}),
    }
    if user.has_perm("projects.add_formdefinition"):
        links["Upload Form"] = reverse_lazy("projects:upload-form", kwargs={"pk": project_pk})

    links["Data"] = reverse_lazy("projects:data", kwargs={"pk": project_pk})
    links["QR"] = reverse_lazy("projects:qrmanager", kwargs={"pk": project_pk})
    links["Knowledge Base"] = reverse_lazy("projects:knowledge-base", kwargs={"pk": project_pk})
    return links


def build_form_management_links(user, survey):
    links = {}
    if user.has_perm("projects.change_formdefinition"):
        links["Update Form"] = reverse_lazy("projects:edit-form", kwargs={"pk": survey.pk})
        links["API Integrations"] = reverse_lazy("projects:form-api-config", kwargs={"pk": survey.pk})
        links["Reference Data"] = reverse_lazy("projects:form-reference-data", kwargs={"pk": survey.pk})
        links["Form Reactions"] = reverse_lazy("projects:form-reactions", kwargs={"pk": survey.pk})
    return links


def build_form_data_links(form_pk):
    return {
        "Summary": "#",
        "Tabular": reverse_lazy("projects:form-data", kwargs={"pk": form_pk}),
        "Charts": reverse_lazy("projects:form-data-charts", kwargs={"pk": form_pk}),
        "Map": reverse_lazy("projects:form-data-map", kwargs={"pk": form_pk}),
        "Location Summary": reverse_lazy("projects:form-data-location-summary", kwargs={"pk": form_pk}),
    }


class ProjectListView(PermissionRequiredMixin, generic.ListView):
    permission_required = "projects.view_project"

    """Project Listing"""
    model = Project
    context_object_name = "projects"
    template_name = "projects/lists.html"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectListView, self).dispatch(*args, **kwargs)

    def get_context_data(self, *args, **kwargs):
        context = super(ProjectListView, self).get_context_data(**kwargs)
        context["title"] = "Projects Directory"

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": "#"},
        ]

        # Add links to context
        context["links"] = build_project_directory_links(self.request.user)

        return context


class ProjectDetailView(PermissionRequiredMixin, generic.DetailView):
    permission_required = "projects.view_project"

    """View details"""
    model = Project
    context_object_name = "project"
    template_name = "projects/show.html"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectDetailView, self).dispatch(*args, **kwargs)

    def get_context_data(self, *args, **kwargs):
        context = super(ProjectDetailView, self).get_context_data(**kwargs)
        context["title"] = "Project Information"

        return context

    def get(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        context = {"project": project}

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": project.title, "url": "#"},
        ]

        # Add links to context
        context["links"] = build_project_workspace_links(request.user, kwargs["pk"])

        return render(request, self.template_name, context)


class ProjectCreateView(PermissionRequiredMixin, generic.CreateView):
    permission_required = "projects.add_project"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectCreateView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        context = {"title": "Create Project", "form": ProjectForm()}
        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": "Create Project", "url": "#"},
        ]

        # Add links to context
        context["links"] = build_project_directory_links(request.user)

        return render(request, "projects/create.html", context)

    def post(self, request, *args, **kwargs):
        form = ProjectForm(request.POST)

        if form.is_valid():
            project = form.save(commit=False)
            project.code = utils.generate_unique_code(Project, "code", 5)
            project.created_by = request.user
            project.save()

            # success response
            return HttpResponse(
                '<div class="bg-teal-100 rounded-b text-teal-900 rounded-sm text-sm px-4 py-4">Project created.</div>'
            )
        else:
            # error response
            errors = []
            for field_errors in form.errors.values():
                errors.extend(field_errors)

            return HttpResponse(
                '<div class="bg-red-100 text-red-900 rounded-sm text-sm px-4 py-3">'
                + "<br>".join(errors)
                + "</div>"
            )


class ProjectUpdateView(PermissionRequiredMixin, generic.UpdateView):
    permission_required = "projects.change_project"

    """View to update"""
    model = Project
    context_object_name = "project"
    template_name = "projects/edit.html"

    def get(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        form = ProjectForm(instance=project)

        # create directory
        context = {"title": project.title, "project": project, "form": form}

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": project.title, "url": "#"},
        ]

        # Add links to context
        context["links"] = build_project_directory_links(request.user)

        return render(request, "projects/edit.html", context)

    def post(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        form = ProjectForm(request.POST, instance=project)

        if form.is_valid():
            project = form.save(commit=False)
            project.updated_by = request.user
            form.save()

            # success response
            return HttpResponse('<div class="bg-teal-100 rounded-b text-teal-900 rounded-sm text-sm px-4 py-4">Project updated.</div>')
        else:
            # error response
            errors = []
            for field_errors in form.errors.values():
                errors.extend(field_errors)

            return HttpResponse(
                '<div class="bg-red-100 text-red-900 rounded-sm text-sm px-4 py-3">'
                + "<br>".join(errors)
                + "</div>"
            )


class ProjectDeleteConfirmView(PermissionRequiredMixin, generic.DetailView):
    permission_required = "projects.delete_project"
    model = Project
    template_name = "projects/_delete_confirm_modal.html"

    def get_object(self, queryset=None):
        return get_accessible_project_or_404(self.request.user, self.kwargs["pk"])


class ProjectDeleteView(PermissionRequiredMixin, generic.TemplateView):
    """View to delete project"""
    permission_required = "projects.delete_project"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectDeleteView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        try:
            project = get_accessible_project_or_404(request.user, kwargs["pk"])
            project.deleted = 1
            project.save()

            return JsonResponse(
                {"error": False, "success_msg": "Project deleted"}, status=200
            )
        except:
            return JsonResponse(
                {"error": True, "error_msg": "Failed to delete project"}, status=404
            )


class ProjectActivateView(PermissionRequiredMixin, generic.TemplateView):
    """View to activate or deactivate a project"""
    permission_required = "projects.change_project"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectActivateView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        try:
            project = get_accessible_project_or_404(request.user, kwargs["pk"])
            project.active = not project.active
            project.save()

            return JsonResponse(
                {
                    "error": False,
                    "success_msg": "Project activated."
                    if project.active
                    else "Project deactivated.",
                    "active": project.active,
                },
                status=200,
            )
        except:
            return JsonResponse(
                {"error": True, "error_msg": "Project not found."}, status=404
            )


class ProjectMembersListView(PermissionRequiredMixin, generic.TemplateView):
    """View to list all project members"""
    permission_required = "projects.view_project"

    def get(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        assignable_context = build_assignable_member_sections(project)

        context = {
            "title": "Project Members",
            "project": project,
            "assignable_sections": assignable_context["sections"],
            "assigned_member_ids": assignable_context["assigned_member_ids"],
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": project.title, "url": "#"},
        ]

        context["links"] = build_project_workspace_links(request.user, kwargs["pk"])
        context["can_assign_members"] = request.user.has_perm("projects.change_projectmember")

        # render view
        return render(request, "projects/members.html", context=context)


class ProjectAssignMembersView(PermissionRequiredMixin, generic.View):
    """Assign project members from eligible user roles."""
    permission_required = "projects.change_projectmember"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectAssignMembersView, self).dispatch(*args, **kwargs)

    def post(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        assignable_context = build_assignable_member_sections(project)
        eligible_user_ids = set(assignable_context["eligible_user_ids"])
        selected_user_ids = {
            int(user_id)
            for user_id in request.POST.getlist("member_ids")
            if user_id.isdigit() and int(user_id) in eligible_user_ids
        }

        with transaction.atomic():
            existing_members = {
                member.member_id: member
                for member in ProjectMember.objects.filter(
                    project=project, member_id__in=eligible_user_ids
                )
            }

            for user_id in eligible_user_ids:
                should_be_active = user_id in selected_user_ids
                member = existing_members.get(user_id)

                if member:
                    if member.active != should_be_active:
                        member.active = should_be_active
                        member.save(update_fields=["active", "updated_at"])
                elif should_be_active:
                    ProjectMember.objects.create(
                        project=project,
                        member_id=user_id,
                        active=True,
                    )

        messages.success(request, "Project members updated.")
        return HttpResponseRedirect(reverse_lazy("projects:members", kwargs={"pk": project.pk}))


class ProjectMemberCredibilityUpdateView(PermissionRequiredMixin, generic.View):
    permission_required = "projects.change_projectmember"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectMemberCredibilityUpdateView, self).dispatch(*args, **kwargs)

    def post(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        member = get_object_or_404(ProjectMember, pk=kwargs["member_pk"], project=project)

        try:
            score = int(request.POST.get("credibility_score", "").strip())
        except (TypeError, ValueError, AttributeError):
            return JsonResponse(
                {"success": False, "error_msg": "Credibility score must be a valid integer."},
                status=400,
            )

        if score < 0 or score > 100:
            return JsonResponse(
                {"success": False, "error_msg": "Credibility score must be between 0 and 100."},
                status=400,
            )

        member.credibility_score = score
        member.save(update_fields=["credibility_score", "updated_at"])

        return JsonResponse(
            {
                "success": True,
                "success_msg": "Credibility score updated.",
                "credibility_score": member.credibility_score,
            }
        )


class ProjectMemberStatsView(PermissionRequiredMixin, generic.View):
    permission_required = "projects.view_project"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectMemberStatsView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        member = get_object_or_404(
            ProjectMember.objects.select_related("member", "project"),
            pk=kwargs["member_pk"],
            project=project,
        )
        user = member.member

        if not user:
            return JsonResponse(
                {"success": False, "error_msg": "Project member user is unavailable."},
                status=404,
            )

        project_form_ids = list(project.forms.values_list("id", flat=True))
        project_submissions = FormData.objects.filter(
            form_id__in=project_form_ids,
            created_by=user,
            deleted=0,
        )
        global_submissions = FormData.objects.filter(created_by=user, deleted=0)

        uploads_by_form = (
            project_submissions.values("form__title")
            .annotate(total=Count("id"))
            .order_by("-total", "form__title")[:5]
        )

        stats = {
            "member_name": user.get_full_name() or user.username,
            "username": user.username,
            "email": user.email or "No email provided",
            "last_login": user.last_login.strftime("%d-%m-%Y %H:%M") if user.last_login else "Never",
            "date_joined": user.date_joined.strftime("%d-%m-%Y %H:%M") if user.date_joined else "",
            "credibility_score": member.credibility_score,
            "project_uploads": project_submissions.count(),
            "all_uploads": global_submissions.count(),
            "forms_contributed": project_submissions.values("form_id").distinct().count(),
            "last_submission_at": (
                project_submissions.order_by("-created_at").values_list("created_at", flat=True).first().strftime("%d-%m-%Y %H:%M")
                if project_submissions.exists()
                else "No submissions yet"
            ),
            "active_membership": member.active,
            "top_forms": [
                {"form_title": row["form__title"], "total": row["total"]}
                for row in uploads_by_form
            ],
        }

        return JsonResponse({"success": True, "stats": stats})


class ProjectDataView(PermissionRequiredMixin, generic.TemplateView):
    """View to list all project data"""
    permission_required = "projects.view_project"

    def get(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])

        # Include child forms so their complete datasets can be browsed directly.
        root_forms = FormDefinition.objects.filter(project=project).order_by("-is_root", "code")

        root_forms_json = list(
            root_forms.values(
                "id", "code", "title", "short_title", "description", "short_description", "active", "is_root", "children"
            )
        )

        for form in root_forms_json:
            form["has_children"] = bool((form["children"] or "").strip())
            form["fill_url"] = reverse("projects:form-fill", kwargs={"pk": form["id"]}) if form["active"] == 1 else ""
            form["import_url"] = reverse("projects:form-data-import", kwargs={"pk": form["id"]}) if form["active"] == 1 and (request.user.has_perm("projects.add_formdata") or request.user.has_perm("projects.change_formdata")) else ""

        # create context
        context = {
            "title": project.title,
            "project": project,
            "forms_json": root_forms_json,
            "initial_form_id": next((str(form["id"]) for form in root_forms_json if str(form["id"]) == request.GET.get("form_id")), str(root_forms_json[0]["id"]) if root_forms_json else ""),
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": project.title, "url": ""},
        ]

        # Add links to context
        context["links"] = build_project_workspace_links(request.user, kwargs["pk"])

        # render view
        return render(request, "projects/data.html", context=context)


class SurveyListView(PermissionRequiredMixin, generic.TemplateView):
    """View to list all surveys"""
    permission_required = "projects.view_formdefinition"

    def get(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        # context
        context = {
            "title": "Project Forms",
            "project": project,
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": "Project Forms", "url": ""},
        ]

        # Add links to context
        context["links"] = build_project_workspace_links(request.user, kwargs["pk"])
        context["can_upload_form"] = request.user.has_perm("projects.add_formdefinition")

        # render view
        return render(request, "surveys/lists.html", context=context)


class SurveyCreateView(PermissionRequiredMixin, generic.CreateView):
    """Register new Survey"""
    permission_required = "projects.add_formdefinition"

    def get(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])

        context = {
            "title": "Upload Form",
            "project": project,
            "form": SurveyAddForm(project=project),
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": "Upload Form", "url": ""},
        ]

        context["links"] = build_project_workspace_links(request.user, kwargs["pk"])

        # render view
        return render(request, "surveys/upload.html", context=context)

    def post(self, request, *args, **kwargs):
        # get project
        project = get_accessible_project_or_404(request.user, kwargs["pk"])

        # survey form
        form = SurveyAddForm(request.POST, request.FILES, project=project)

        if form.is_valid():
            # process form
            survey_form = form.save(commit=False)
            survey_form.project = project
            survey_form.created_by = self.request.user
            form.save()

            # success response
            return HttpResponse(
                '<div class="bg-teal-100 rounded-b text-teal-900 rounded-sm text-sm px-4 py-4">Form uploaded Succesfully</div>'
            )
        else:
            # error response
            return HttpResponse(
                f'<div class="bg-red-100 rounded-b text-red-900 rounded-sm text-sm px-4 py-4">{form.errors}</div>'
            )


class SurveyUpdateView(PermissionRequiredMixin, generic.UpdateView):
    """Edit Survey"""
    permission_required = "projects.change_formdefinition"

    def get(self, request, *args, **kwargs):
        # survey
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])

        # context
        context = {
            "title": f"{survey.title} - Update Form",
            "survey": survey,
            "form": SurveyUpdateForm(instance=survey, project=survey.project),
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": survey.title, "url": reverse_lazy("projects:forms", kwargs={"pk": survey.project.pk})},
        ]

        # Add links to context
        context["links"] = build_form_management_links(request.user, survey)

        # render view
        return render(request, "surveys/edit.html", context=context)

    def post(self, request, *args, **kwargs):
        # survey
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])

        # survey form
        survey_form = SurveyUpdateForm(
            request.POST, request.FILES, instance=survey, project=survey.project
        )

        if survey_form.is_valid():
            survey = survey_form.save(commit=False)
            survey.updated_by = self.request.user
            survey.save()

            # success response
            return HttpResponse(
                '<div class="bg-teal-100 rounded-b text-teal-900 rounded-sm text-sm px-4 py-4">Form uploaded Succesfully</div>'
            )

        else:
            # error response
            return HttpResponse(
                f'<div class="bg-red-100 rounded-b text-red-900 rounded-sm text-sm px-4 py-4">{survey_form.errors}</div>'
            )


class SurveyDeleteView(PermissionRequiredMixin, generic.DeleteView):
    """Delete survey"""
    permission_required = "projects.delete_formdefinition"

    model = FormDefinition
    template_name = "surveys/confirm_delete.html"

    def get_object(self, queryset=None):
        return get_accessible_survey_or_404(self.request.user, self.kwargs["pk"])

    def get_success_url(self):
        # success response
        return HttpResponse(
            '<div class="bg-teal-100 rounded-b text-teal-900 rounded-sm text-sm px-4 py-4">Form deleted Succesfully</div>'
            )


class SurveyAPIConfig(PermissionRequiredMixin, generic.TemplateView):
    template_name = "surveys/api_config.html"
    permission_required = "projects.change_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyAPIConfig, self).dispatch(*args, **kwargs)

    def get_payload_config(self, survey):
        return (
            survey.payload_configs.order_by("id").first()
            or FormPayloadConfig(form=survey, method="POST", headers={})
        )

    def get_context(
        self,
        survey,
        config_form=None,
        field_map_formset=None,
        value_mapping_formset=None,
    ):
        payload_config = self.get_payload_config(survey)

        if config_form is None:
            config_form = FormPayloadConfigForm(instance=payload_config)

        if field_map_formset is None:
            field_map_formset = FormPayloadFieldMapFormSet(instance=payload_config)

        if value_mapping_formset is None:
            value_mapping_formset = FormValueMappingFormSet(instance=payload_config)

        context = {
            "title": f"{survey.title} - API Integrations",
            "survey": survey,
            "payload_config": payload_config,
            "config_form": config_form,
            "field_map_formset": field_map_formset,
            "value_mapping_formset": value_mapping_formset,
            "has_saved_config": bool(payload_config.pk),
            "open_field_map_modal": field_map_formset.total_error_count() > 0,
            "open_value_mapping_modal": value_mapping_formset.total_error_count() > 0,
            "field_map_count": payload_config.field_maps.count() if payload_config.pk else 0,
            "value_mapping_count": payload_config.value_mappings.count() if payload_config.pk else 0,
        }

        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": survey.title, "url": reverse_lazy("projects:forms", kwargs={"pk": survey.project.pk}),},
            {"name": "API Integration", "url": "#"},
        ]

        # Add links to context
        context["links"] = build_form_management_links(self.request.user, survey)

        # render view
        return context

    def get(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        context = self.get_context(survey)
        return render(request, self.template_name, context)

    def post(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        payload_config = self.get_payload_config(survey)
        action = request.POST.get("action") or "save-api-config"

        config_form = FormPayloadConfigForm(request.POST, instance=payload_config)
        field_map_formset = FormPayloadFieldMapFormSet(request.POST, instance=payload_config)
        value_mapping_formset = FormValueMappingFormSet(request.POST, instance=payload_config)

        if action == "save-api-config":
            if config_form.is_valid():
                try:
                    with transaction.atomic():
                        payload_config = config_form.save(commit=False)
                        payload_config.form = survey
                        payload_config.save()
                    messages.success(request, "API configuration saved. You can now add field maps and value mappings.")
                except Exception as error:
                    messages.error(request, f"Failed to save API configuration: {error}")
            else:
                messages.error(request, "Please correct the configuration errors below.")

            context = self.get_context(
                survey,
                config_form=config_form,
                field_map_formset=FormPayloadFieldMapFormSet(instance=self.get_payload_config(survey)),
                value_mapping_formset=FormValueMappingFormSet(instance=self.get_payload_config(survey)),
            )
            return render(request, self.template_name, context)

        if not payload_config.pk:
            messages.error(request, "Save the API configuration first before adding mappings.")
            context = self.get_context(
                survey,
                config_form=config_form,
                field_map_formset=field_map_formset,
                value_mapping_formset=value_mapping_formset,
            )
            return render(request, self.template_name, context)

        if action == "save-field-maps":
            field_map_formset = FormPayloadFieldMapFormSet(request.POST, instance=payload_config)
            if field_map_formset.is_valid():
                try:
                    with transaction.atomic():
                        field_map_formset.save()
                    messages.success(request, "Field maps saved.")
                except Exception as error:
                    messages.error(request, f"Failed to save field maps: {error}")
            else:
                messages.error(request, "Please correct the field map errors below.")

            context = self.get_context(
                survey,
                config_form=FormPayloadConfigForm(instance=payload_config),
                field_map_formset=field_map_formset,
                value_mapping_formset=FormValueMappingFormSet(instance=payload_config),
            )
            context["open_field_map_modal"] = True
            return render(request, self.template_name, context)

        if action == "save-value-mappings":
            value_mapping_formset = FormValueMappingFormSet(request.POST, instance=payload_config)
            if value_mapping_formset.is_valid():
                try:
                    with transaction.atomic():
                        value_mapping_formset.save()
                    messages.success(request, "Value mappings saved.")
                except Exception as error:
                    messages.error(request, f"Failed to save value mappings: {error}")
            else:
                messages.error(request, "Please correct the value mapping errors below.")

            context = self.get_context(
                survey,
                config_form=FormPayloadConfigForm(instance=payload_config),
                field_map_formset=FormPayloadFieldMapFormSet(instance=payload_config),
                value_mapping_formset=value_mapping_formset,
            )
            context["open_value_mapping_modal"] = True
            return render(request, self.template_name, context)

        if (
            config_form.is_valid()
            and field_map_formset.is_valid()
            and value_mapping_formset.is_valid()
        ):
            try:
                with transaction.atomic():
                    payload_config = config_form.save(commit=False)
                    payload_config.form = survey
                    payload_config.save()
                    field_map_formset.instance = payload_config
                    field_map_formset.save()
                    value_mapping_formset.instance = payload_config
                    value_mapping_formset.save()

                if action == "save-value-mappings":
                    messages.success(request, "Value mappings saved.")
                else:
                    messages.success(request, "API configuration saved.")
            except Exception as error:
                messages.error(request, f"Failed to save API configuration: {error}")
        else:
            messages.error(request, "Please correct the errors below.")

        context = self.get_context(
            survey,
            config_form=config_form,
            field_map_formset=field_map_formset,
            value_mapping_formset=value_mapping_formset,
        )
        return render(request, self.template_name, context)


class SurveyReferenceDataView(PermissionRequiredMixin, generic.TemplateView):
    """Survey Reference Data"""
    template_name = "surveys/reference_data.html"
    permission_required = "projects.change_formdefinition"

    def get_context(self, survey, ohkr_score_form=None):
        context = {
            "title": f"{survey.title} - Reference Data",
            "survey": survey,
            "ohkr_score_form": ohkr_score_form or OHKRScoreForm(survey=survey),
            "ohkr_scores": (
                OHKRScore.objects.filter(specie__form=survey)
                .select_related("disease", "specie", "clinical_sign")
                .order_by("disease__name", "specie__name", "clinical_sign__name")
            ),
        }

        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": survey.title, "url": reverse_lazy("projects:forms", kwargs={"pk": survey.project.pk}),},
            {"name": "Reference Data", "url": "#"},
        ]

        # Add links to context
        context["links"] = build_form_management_links(self.request.user, survey)
        return context

    def get(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        return render(request, self.template_name, context=self.get_context(survey))
    
    def post(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        action = request.POST.get("action")

        if action == "add-ohkr-score":
            form = OHKRScoreForm(request.POST, survey=survey)
            if form.is_valid():
                score = form.save()
                return JsonResponse(
                    {
                        "success": True,
                        "success_msg": "OHKR score added successfully.",
                        "score": {
                            "id": str(score.pk),
                            "disease": score.disease.name,
                            "specie": score.specie.name if score.specie else "",
                            "clinical_sign": score.clinical_sign.name if score.clinical_sign else "",
                            "value": score.score,
                        },
                    }
                )

            return JsonResponse(
                {
                    "success": False,
                    "error_msg": "Please correct the OHKR score errors.",
                    "errors": {
                        field: [str(error) for error in errors]
                        for field, errors in form.errors.items()
                    },
                },
                status=400,
            )

        return JsonResponse(
            {"success": False, "error_msg": "Unsupported reference data action."},
            status=400,
        )


class SurveyReactionView(PermissionRequiredMixin, generic.TemplateView):
    """Survey Form Reactions"""
    template_name = "surveys/reactions.html"
    permission_required = "projects.change_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyReactionView, self).dispatch(*args, **kwargs)

    def get_edit_instance(self, survey):
        reaction_id = self.request.GET.get("reaction")
        if not reaction_id:
            return None
        return get_object_or_404(FormReaction, pk=reaction_id, form=survey)

    def get_context(self, survey, reaction_form=None):
        edit_instance = self.get_edit_instance(survey)
        reaction_form = reaction_form or FormReactionForm(instance=edit_instance)

        context = {
            "title": f"{survey.title} - Form Reactions",
            "survey": survey,
            "reaction_form": reaction_form,
            "edit_instance": edit_instance,
            "reactions": FormReaction.objects.filter(form=survey).prefetch_related("actions").order_by("priority", "rule_name"),
            "reaction_actions": ReactionAction.objects.order_by("action_type", "action_name"),
        }

        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": survey.title, "url": reverse_lazy("projects:forms", kwargs={"pk": survey.project.pk})},
            {"name": "Form Reactions", "url": "#"},
        ]

        context["links"] = build_form_management_links(self.request.user, survey)
        return context

    def get(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        return render(request, self.template_name, self.get_context(survey))

    def post(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        reaction_id = request.POST.get("reaction_id")
        edit_instance = None

        if reaction_id:
            edit_instance = get_object_or_404(FormReaction, pk=reaction_id, form=survey)

        reaction_form = FormReactionForm(request.POST, instance=edit_instance)
        if reaction_form.is_valid():
            reaction = reaction_form.save(commit=False)
            reaction.form = survey
            reaction.save()
            reaction_form.save_m2m()
            messages.success(
                request,
                "Form reaction updated successfully." if edit_instance else "Form reaction created successfully.",
            )
            return HttpResponseRedirect(reverse_lazy("projects:form-reactions", kwargs={"pk": survey.pk}))

        messages.error(request, "Please correct the reaction errors below.")
        return render(request, self.template_name, self.get_context(survey, reaction_form=reaction_form))


class SurveyReactionDeleteView(PermissionRequiredMixin, generic.View):
    permission_required = "projects.change_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyReactionDeleteView, self).dispatch(*args, **kwargs)

    def post(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        reaction = get_object_or_404(FormReaction, pk=kwargs["reaction_pk"], form=survey)
        reaction.delete()
        messages.success(request, "Form reaction deleted successfully.")
        return HttpResponseRedirect(reverse_lazy("projects:form-reactions", kwargs={"pk": survey.pk}))


class SurveyAttachmentView(PermissionRequiredMixin, generic.TemplateView):
    """Survey Attachment"""
    permission_required = "projects.change_formdefinition"
    def get(self, request, *args, **kwargs):
        # survey
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])

        # context
        context = {
            "title": survey.title,
            "survey": survey,
            "attachments": survey.attachments.all(),
            "form": SurveyAttachmentForm()
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": survey.title, "url": reverse_lazy("projects:forms", kwargs={"pk": survey.project.pk})},
        ]

        # Add links to context
        context["links"] = build_form_management_links(request.user, survey)

        # render view
        return render(request, "surveys/attachments.html", context=context)
    
    def post(self, request, *args, **kwargs):
        survey = get_accessible_survey_or_404(request.user, kwargs["pk"])
        form = SurveyAttachmentForm(request.POST, request.FILES)

        if form.is_valid():
            cur_obj = form.save(commit=False)
            cur_obj.form = survey
            #TODO: work on the versioning of the attachment
            cur_obj.save()

            # success response
            return HttpResponse(
                '<div class="bg-teal-100 rounded-b text-teal-900 rounded-sm text-sm px-4 py-4">Form attachment uploaded.</div>'
            )
        else:
            # error response
            errors = []
            for field_errors in form.errors.values():
                errors.extend(field_errors)

            return HttpResponse(
                '<div class="bg-red-100 text-red-900 rounded-sm text-sm px-4 py-3">'
                + "<br>".join(errors)
                + "</div>"
            )


class SurveyDataExportView(PermissionRequiredMixin, generic.View):
    """Export form data into csv"""
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyDataExportView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        # get form
        cur_form = get_accessible_survey_or_404(request.user, kwargs["pk"])
        adata = FormData.objects.filter(form_id=cur_form.id, deleted=0).order_by("pk")

        if "parent_id" in request.GET and request.GET["parent_id"]:
            adata = adata.filter(parent_id=request.GET["parent_id"])

        if request.GET.get("submission_id"):
            adata = adata.filter(uuid=request.GET["submission_id"])

        # create filename
        now = datetime.now()

        # create csv response
        response = HttpResponse(content_type='text/csv')
        filename = f"{slugify(cur_form.title) or 'form'}_{now.strftime('%Y%m%d_%H%M%S')}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        writer = csv.writer(response)
        writer.writerows(export_rows(cur_form, adata, language=request.GET.get("lang"), include_children=request.GET.get("include_children") == "1"))

        return response


class SurveyDataView(PermissionRequiredMixin, generic.DetailView):
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyDataView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        # get form
        cur_form = get_accessible_survey_or_404(request.user, kwargs["pk"])
        data = utils.load_json(cur_form.form_defn)
        lang = request.GET.get("lang") or None
        if lang and lang not in data.get("languages", []):
            lang = None
        form_title = utils.get_localized_form_title(data, lang=lang) or cur_form.title

        fields = [field for field in WebFormDefinitionService(cur_form, language=lang).fields() if not field["is_note"]]
        cols = ["UUID", "Submitted", "Workflow State"] + [field["label"] for field in fields]
        keys = ["_uuid", "_submitted", "_workflow"] + [field["name"] for field in fields]
        workflow_state = FormDataWorkflow.objects.filter(form_data_id=OuterRef("pk")).order_by("-created_at", "-pk").values("workflow_state")[:1]
        adata = FormData.objects.filter(form_id=cur_form.id, deleted=0).annotate(table_workflow=Subquery(workflow_state)).prefetch_related("files").order_by("-submitted_at", "-created_at")
        if request.GET.get("parent_id"):
            adata = adata.filter(parent_id=request.GET["parent_id"])

        rows, images, extra_images = [], {}, {}
        field_names = {field["name"]: index + 3 for index, field in enumerate(fields)}
        for item in adata:
            payload = structured_value(item.form_data)
            payload = payload if isinstance(payload, dict) else {}
            submitted = item.submitted_at or item.created_at
            row = [str(item.uuid), submitted.strftime("%d-%m-%Y %H:%M") if submitted else "", item.table_workflow or "Submitted"]
            row_images = {}
            for index, field in enumerate(fields, 3):
                value = payload.get(field["name"])
                row.append(display_value(value, field))
                urls = images_from_value(value, field["type"] in {"image", "photo"})
                if urls:
                    row_images[str(index)] = urls
            for attachment in item.files.all():
                if attachment.file_type != "image" or not attachment.file:
                    continue
                urls = images_from_value(attachment.file.url, declared_image=True)
                if not urls:
                    continue
                if attachment.field_name in field_names:
                    index = str(field_names[attachment.field_name])
                    row_images[index] = list(dict.fromkeys(row_images.get(index, []) + urls))
                else:
                    extra_images.setdefault(str(item.uuid), []).extend(urls)
            images[str(item.uuid)] = row_images
            row.extend([coordinates(item.gps) or display_value(item.gps), str(item.response_id) if item.response_id is not None else ""])
            rows.append(row)
        if extra_images:
            image_index = len(cols)
            cols.append("Images")
            keys.append("_images")
            for row in rows:
                row.insert(image_index, "")
                urls = extra_images.get(row[0])
                if urls:
                    images[row[0]][str(image_index)] = list(dict.fromkeys(urls))
        cols.extend(["GPS", "ResponseID"])
        keys.extend(["_gps", "_response_id"])
        return JsonResponse({
            "form_title": form_title, "language": lang or utils.get_form_language(data),
            "cols": cols, "column_keys": keys, "images": images, "data": rows,
        })


class SurveyDataInstanceView(PermissionRequiredMixin, generic.TemplateView):
    """View to list all project form data"""
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyDataInstanceView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        # get form data
        data_id = kwargs["data_id"]
        form_data = get_object_or_404(FormData, uuid=data_id, deleted=0)
        get_accessible_project_or_404(request.user, form_data.form.project.pk)
        form_definition = utils.load_json(form_data.form.form_defn)
        localized_form_title = (
            utils.get_localized_form_title(form_definition) or form_data.form.title
        )

        # convert form data to JSON
        attachments = [
            {
                "id": str(file.id),
                "name": file.original_name or file.file.name.split("/")[-1],
                "url": file.file.url,
                "type": file.file_type,
            }
            for file in form_data.files.all()
            if getattr(file, "file", None)
        ]
        if form_data.photo:
            attachments.append(
                {
                    "id": "form-data-photo",
                    "name": form_data.photo.name.split("/")[-1],
                    "url": form_data.photo.url,
                    "type": "image",
                }
            )

        cur_data_json = {
            "id": form_data.form.id,
            "data_id": form_data.uuid,
            "title": form_data.title.replace("'", ""),
            "form_title": localized_form_title,
            "form_code": form_data.form.code,
            "form_data": form_data.form_data,
            "attachments": attachments,
            "media_url": settings.MEDIA_URL,
            "edit_url": reverse_lazy("projects:form-data-edit", kwargs={"data_id": form_data.uuid}),
            "updated_by": (
                form_data.updated_by.get_full_name().strip() or form_data.updated_by.username
                if form_data.updated_by
                else ""
            ),
            "last_updated_by": (
                form_data.last_updated_by.get_full_name().strip() or form_data.last_updated_by.username
                if form_data.last_updated_by
                else ""
            ),
        }

        # get form
        cur_form = FormDefinition.objects.get(id=form_data.form.pk)

        # get childrens
        children_forms = related_child_forms(cur_form).annotate(
            submission_count=Count(
                "form_data",
                filter=Q(form_data__parent_id=form_data.uuid, form_data__deleted=0),
            )
        ).order_by("code")

        children_forms_json = list(
            children_forms.values(
                "id", "code", "title", "short_title", "description", "short_description", "active", "submission_count", "children"
            )
        )

        for child in children_forms_json:
            child["has_children"] = bool((child["children"] or "").strip())
            child["all_data_url"] = reverse("projects:data", kwargs={"pk": cur_form.project_id}) + "?" + urlencode({"form_id": child["id"]})
            child["fill_url"] = (
                reverse("projects:form-fill", kwargs={"pk": child["id"]})
                + "?" + urlencode({"parent_id": form_data.uuid})
                if child["active"] == 1 else ""
            )
            child["import_url"] = (
                reverse("projects:form-data-import", kwargs={"pk": child["id"]})
                + "?" + urlencode({"parent_id": form_data.uuid})
                if child["active"] == 1 and (request.user.has_perm("projects.add_formdata") or request.user.has_perm("projects.change_formdata")) else ""
            )

        context = {
            "title": cur_form.title,
            "cur_data_json": cur_data_json,
            "cur_form": cur_form,
            "project": cur_form.project,
            "children_forms_json": children_forms_json,
            "parent_instance": parent_submission_for(form_data),
        }

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {
                "name": cur_form.project.title,
                "url": reverse_lazy(
                    "projects:data", kwargs={"pk": cur_form.project.pk}
                ),
            },
            {"name": cur_form.title, "url": ""},
        ]

        # Add links to context
        context["links"] = build_project_workspace_links(request.user, cur_form.project.pk)

        # render view
        return render(request, "surveys/data.html", context=context)


class SurveyDataMessagesView(PermissionRequiredMixin, generic.View):
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyDataMessagesView, self).dispatch(*args, **kwargs)

    def get_form_data(self):
        form_data = get_object_or_404(FormData, uuid=self.kwargs["data_id"])
        get_accessible_project_or_404(self.request.user, form_data.form.project.pk)
        return form_data

    def get_or_create_conversation(self, form_data):
        conversation = (
            Conversation.objects.filter(form=form_data.form, instance=form_data)
            .prefetch_related("participants", "messages__sender")
            .order_by("-updated_at")
            .first()
        )

        if conversation:
            if not conversation.participants.filter(pk=self.request.user.pk).exists():
                conversation.participants.add(self.request.user)
            return conversation

        conversation = Conversation.objects.create(
            title=form_data.title or f"Conversation for {form_data.uuid}",
            form=form_data.form,
            instance=form_data,
            created_by=self.request.user,
        )

        participant_ids = {self.request.user.pk}
        if form_data.created_by_id:
            participant_ids.add(form_data.created_by_id)

        conversation.participants.set(User.objects.filter(pk__in=participant_ids))
        return conversation

    def serialize_message(self, message):
        sender_name = (
            message.sender.get_full_name().strip()
            if message.sender and message.sender.get_full_name().strip()
            else message.sender.username
            if message.sender
            else "System"
        )
        return {
            "id": str(message.id),
            "text": message.text,
            "created_at": message.created_at.strftime("%d %b %Y, %H:%M") if message.created_at else "",
            "is_read": message.is_read,
            "direction": "outgoing" if message.sender_id == self.request.user.id else "incoming",
            "sender_name": sender_name,
        }

    def get(self, request, *args, **kwargs):
        form_data = self.get_form_data()
        conversation = self.get_or_create_conversation(form_data)

        conversation.messages.filter(is_read=False).exclude(sender=request.user).update(
            is_read=True
        )

        messages_data = [
            self.serialize_message(message)
            for message in conversation.messages.select_related("sender").order_by("created_at")
        ]

        participant_names = [
            participant.get_full_name().strip() or participant.username
            for participant in conversation.participants.exclude(pk=request.user.pk)
        ]

        return JsonResponse(
            {
                "conversation_id": str(conversation.id),
                "title": conversation.title or f"Conversation for {form_data.uuid}",
                "participants": participant_names,
                "messages": messages_data,
            }
        )

    def post(self, request, *args, **kwargs):
        form_data = self.get_form_data()
        conversation = self.get_or_create_conversation(form_data)

        text = (request.POST.get("text") or "").strip()
        if not text:
            return JsonResponse(
                {"success": False, "error": "Reply message is required."},
                status=400,
            )

        message = Message.objects.create(
            conversation=conversation,
            sender=request.user,
            text=text,
            external_id=str(uuid.uuid4()),
        )

        return JsonResponse(
            {
                "success": True,
                "message": self.serialize_message(message),
            }
        )


class SurveyDataWorkflowView(PermissionRequiredMixin, generic.View):
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(SurveyDataWorkflowView, self).dispatch(*args, **kwargs)

    def get_form_data(self):
        form_data = get_object_or_404(FormData, uuid=self.kwargs["data_id"])
        get_accessible_project_or_404(self.request.user, form_data.form.project.pk)
        return form_data

    def serialize_user(self, user):
        if not user:
            return ""
        return user.get_full_name().strip() or user.username

    def serialize_state(self, state):
        if not state:
            return None
        return {
            "id": str(state.id),
            "name": state.name,
            "code": state.code,
            "color": state.color or "",
            "is_initial": state.is_initial,
            "is_final": state.is_final,
        }

    def serialize_log(self, log):
        return {
            "id": str(log.id),
            "action_name": log.action_name,
            "from_state": self.serialize_state(log.from_state),
            "to_state": self.serialize_state(log.to_state),
            "action_by": self.serialize_user(log.action_by),
            "metadata": log.metadata or {},
            "created_at": log.created_at.strftime("%d %b %Y, %H:%M") if log.created_at else "",
        }

    def serialize_form_data(self, form_data):
        if not form_data:
            return None

        form_definition = form_data.form
        return {
            "uuid": str(form_data.uuid),
            "title": form_data.title or "",
            "form_title": form_definition.title if form_definition else "",
            "form_code": form_definition.code if form_definition else "",
            "submitted_at": form_data.submitted_at.strftime("%d %b %Y, %H:%M") if form_data.submitted_at else "",
            "created_at": form_data.created_at.strftime("%d %b %Y, %H:%M") if form_data.created_at else "",
            "data": form_data.form_data or {},
        }

    def get(self, request, *args, **kwargs):
        form_data = self.get_form_data()
        workflow = (
            FormDataWorkflow.objects.filter(form_data=form_data)
            .select_related("assigned_group", "assigned_to", "form_data", "form_data__form")
            .first()
        )

        if not workflow:
            return JsonResponse(
                {
                    "has_workflow": False,
                    "message": "No workflow has been initialized for this submission.",
                    "logs": [],
                }
            )

        workflow_definition = getattr(form_data.form, "workflow", None)
        current_state = None
        if workflow_definition:
            current_state = workflow_definition.states.filter(
                code=workflow.workflow_state
            ).first()

        logs = (
            WorkflowActionLog.objects.filter(transition_form_data=form_data)
            .select_related("from_state", "to_state", "action_by")
            .order_by("-created_at")
        )

        return JsonResponse(
            {
                "has_workflow": True,
                "workflow_state": workflow.workflow_state,
                "state": self.serialize_state(current_state),
                "assigned_group": workflow.assigned_group.name if workflow.assigned_group else "",
                "assigned_to": self.serialize_user(workflow.assigned_to),
                "is_locked": workflow.is_locked,
                "is_closed": workflow.is_closed,
                "is_overdue": workflow.is_overdue,
                "escalation_level": workflow.escalation_level,
                "reopened_count": workflow.reopened_count,
                "due_at": workflow.due_at.strftime("%d %b %Y, %H:%M") if workflow.due_at else "",
                "metadata": workflow.metadata or {},
                "form_data": self.serialize_form_data(workflow.form_data),
                "created_at": workflow.created_at.strftime("%d %b %Y, %H:%M") if workflow.created_at else "",
                "updated_at": workflow.updated_at.strftime("%d %b %Y, %H:%M") if workflow.updated_at else "",
                "logs": [self.serialize_log(log) for log in logs],
            }
        )


class ChartsDataView(PermissionRequiredMixin, generic.TemplateView):
    template_name = "surveys/data/charts.html"
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ChartsDataView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        cur_form = get_accessible_survey_or_404(request.user, kwargs["pk"])
        context = {"cur_form": cur_form}
        context["title"] = cur_form.title

        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": "…"},
            {"name": "Projects", "url": "…"},
            {"name": cur_form.project.title, "url": "…"},
            {"name": "Charts", "url": ""},
        ]

        # Add links to context
        context["links"] = build_form_data_links(kwargs["pk"])

        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        """
        Get chart data
        """
        cur_form = get_accessible_survey_or_404(request.user, kwargs["pk"])
        data = utils.load_json(cur_form.form_defn)

        tbl_header_dict = utils.get_table_header(data)
        header_keys = list(tbl_header_dict.keys())

        try:
            payload = json.loads(request.body.decode("utf-8"))
        except Exception:
            payload = request.POST  # fallback for form-encoded

        parent_id = payload.get("parent_id")
        x_axis = payload.get("x_axis")
        y_axis = payload.get("y_axis")  # can be None for count
        agg = (payload.get("agg") or "count").lower()
        date_from = payload.get("date_from")
        date_to = payload.get("date_to")

        # Base queryset (adjust field names to your actual model)
        qs = FormData.objects.filter(form_id=cur_form.id, deleted=0)

        # Parent filter (optional)
        if parent_id:
            qs = qs.filter(parent_id=parent_id)

        # Date filters (optional)
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)

        # Allowed chart fields from the form definition
        allowed_x_y = {k: k for k in header_keys}

        # Allowed aggregation functions
        allowed_aggs = {"count", "sum", "avg", "max", "min"}

        if x_axis not in allowed_x_y:
            return JsonResponse({"error": "Invalid x_axis"}, status=400)
        if agg not in allowed_aggs:
            return JsonResponse({"error": "Invalid agg"}, status=400)
        if agg != "count" and (y_axis not in allowed_x_y):
            return JsonResponse(
                {"error": "Invalid y_axis for numeric aggregation"}, status=400
            )

        # Apply JSON filters (whitelist keys too)
        # for k, v in (filters or {}).items():
        #     if k in allowed_x:
        #         qs = qs.filter(**{allowed_x[k]: v})

        # Extract selected JSON keys as text first. This avoids direct casts on
        # jsonb values, which PostgreSQL rejects for non-numeric strings.
        x_key = allowed_x_y[x_axis]
        qs = qs.annotate(x_value=KeyTextTransform(x_key, "form_data"))

        # ---------- Aggregate (y-axis + agg) ----------
        if agg == "count":
            qs = qs.values("x_value").annotate(value=Count("id"))
        else:
            y_key = allowed_x_y[y_axis]
            qs = qs.annotate(y_value_text=KeyTextTransform(y_key, "form_data"))
            qs = qs.filter(y_value_text__regex=r"^-?\d+(\.\d+)?$")
            y_expr = Cast("y_value_text", output_field=FloatField())

            if agg == "sum":
                qs = qs.values("x_value").annotate(value=Sum(y_expr))
            elif agg == "avg":
                qs = qs.values("x_value").annotate(value=Avg(y_expr))
            elif agg == "max":
                qs = qs.values("x_value").annotate(value=Max(y_expr))
            elif agg == "min":
                qs = qs.values("x_value").annotate(value=Min(y_expr))

        # Order & serialize
        qs = qs.order_by("x_value")
        labels = [row["x_value"] if row["x_value"] is not None else "Unknown" for row in qs]
        data = [row["value"] or 0 for row in qs]

        return JsonResponse(
            {
                "x_axis": x_axis,
                "y_axis": y_axis,
                "agg": agg,
                "labels": labels,
                "data": data,
            }
        )


class MapDataView(PermissionRequiredMixin, generic.TemplateView):
    template_name = "surveys/data/map.html"
    permission_required = "projects.view_formdefinition"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(MapDataView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        # get form
        cur_form = get_accessible_survey_or_404(request.user, kwargs["pk"])
        context = {"cur_form": cur_form}

        # breadcrumbs
        context["breadcrumbs"] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects", "url": reverse_lazy("projects:lists")},
            {
                "name": cur_form.project.title,
                "url": reverse_lazy(
                    "projects:forms", kwargs={"pk": cur_form.project.pk}
                ),
            },
            {"name": "Map", "url": ""},
        ]

        # Add links to context
        context["links"] = build_form_data_links(kwargs["pk"])

        return render(request, self.template_name, context)


def form_definition(request, *args, **kwargs):
    """get form definition"""
    # get form
    try:
        cur_form = get_accessible_survey_or_404(request.user, kwargs["pk"])

        data = utils.load_json(cur_form.form_defn)
        lang = request.GET.get("lang") or None
        if lang and lang not in data.get("languages", []):
            lang = None

        tbl_header_dict = utils.get_table_header(data, lang=lang)
        option_maps = utils.get_field_option_maps(data, lang=lang)
        form_title = utils.get_localized_form_title(data, lang=lang) or cur_form.title
        page_headers = utils.get_page_headers(data, lang=lang)
        resolved_language = lang or utils.get_form_language(data)

        return JsonResponse(
            {
                "data": data,
                "cols": tbl_header_dict,
                "option_maps": option_maps,
                "form_title": form_title,
                "page_headers": page_headers,
                "language": resolved_language,
                "languages": data.get("languages", []),
            }
        )
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=400)


def form_points(request, *args, **kwargs):
    """get form data point for map"""
    # declare points
    points = []

    cur_form = get_accessible_survey_or_404(request.user, kwargs["form_id"])

    # form data
    adata = FormData.objects.filter(form_id=cur_form.id)

    if "parent_id" in request.GET and request.GET["parent_id"]:
        adata = adata.filter(parent_id=request.GET["parent_id"])

    for row in adata:
        # get location from gps field
        location = row.gps

        # separate location
        if location and location.strip():
            lat = None
            lng = None

            try:
                parsed_location = json.loads(location)
            except (TypeError, json.JSONDecodeError):
                parsed_location = None

            if isinstance(parsed_location, dict):
                lat = parsed_location.get("latitude")
                lng = parsed_location.get("longitude")
            elif isinstance(location, str) and "," in location:
                coords = [coord.strip() for coord in location.split(",")]
                if len(coords) >= 2:
                    lat = coords[0]
                    lng = coords[1]
        else:
            lat = None
            lng = None

        # Only add if both numbers exist
        if lat is None or lng is None:
            continue

        try:
            lat = float(lat)
            lng = float(lng)
        except (TypeError, ValueError):
            continue

        points.append(
            {
                "uuid": row.uuid,
                "title": row.title or "",
                "lat": lat,
                "lng": lng,
                "form_data": row.form_data if row.form_data else {},
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )

    return JsonResponse(points, safe=False)







# views.py - Complete QR Manager Views

class ProjectQRManagerView(PermissionRequiredMixin, generic.TemplateView):
    """
    View to manage QR codes for project joining.
    Similar to ProjectDataView with left panel for QR list and right panel for details.
    """
    template_name = 'projects/qrmanager.html'
    permission_required = 'projects.view_project'
    
    def dispatch(self, request, *args, **kwargs):
        self.project = get_object_or_404(Project, pk=kwargs.get('pk'))
        return super().dispatch(request, *args, **kwargs)
    
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        
        # Add project to context
        context['project'] = self.project
        context['qr_form'] = ProjectQRCodeForm()
        
        # Get all QR codes for this project
        context['qr_codes'] = self.project.qr_codes.all().order_by('-created_at')
        
        # Get selected QR code or None
        qr_code_id = self.kwargs.get('qr_code_id') or self.request.GET.get('qr_code_id')
        if qr_code_id:
            context['selected_qr'] = get_object_or_404(ProjectQRCode, pk=qr_code_id, project=self.project)
            # Generate the QR string for display
            context['qr_string'] = context['selected_qr'].get_qr_string(self.request, self.request.user)
        else:
            context['selected_qr'] = None
            context['qr_string'] = None
        
        # Breadcrumbs
        context['breadcrumbs'] = [
            {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
            {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
            {"name": self.project.title, "url": reverse_lazy("projects:show", kwargs={"pk": self.project.pk})},
            {"name": "QR Codes", "url": "#"},
        ]
        
        # Add links to context
        context['links'] = build_project_workspace_links(self.request.user, self.project.pk)
        
        return context


class ProjectQRCodeCreateView(PermissionRequiredMixin, View):
    """Create a new QR code for the project."""
    permission_required = 'projects.add_projectqrcode'
    
    def post(self, request, pk):
        project = get_object_or_404(Project, pk=pk)

        form = ProjectQRCodeForm(request.POST)
        if not form.is_valid():
            for errors in form.errors.values():
                for error in errors:
                    messages.error(request, error)
            return redirect('projects:qrmanager', pk=project.pk)

        qr_code = form.save(commit=False)
        qr_code.project = project
        qr_code.issued_to = request.user
        qr_code.save()

        messages.success(request, f'QR Code "{qr_code.name}" created successfully.')
        return redirect('projects:qrmanager-detail', pk=project.pk, qr_code_id=qr_code.pk)


class ProjectQRCodeUpdateView(PermissionRequiredMixin, View):
    """Update an existing QR code."""
    permission_required = 'projects.change_projectqrcode'
    
    def post(self, request, pk, qr_code_id):
        project = get_object_or_404(Project, pk=pk)
        qr_code = get_object_or_404(ProjectQRCode, pk=qr_code_id, project=project)

        form = ProjectQRCodeForm(request.POST, instance=qr_code)
        if not form.is_valid():
            for errors in form.errors.values():
                for error in errors:
                    messages.error(request, error)
            return redirect('projects:qrmanager-detail', pk=project.pk, qr_code_id=qr_code.pk)

        qr_code = form.save(commit=False)
        if qr_code.issued_to_id is None:
            qr_code.issued_to = request.user
        qr_code.save()
        
        messages.success(request, f'QR Code "{qr_code.name}" updated successfully.')
        return redirect('projects:qrmanager-detail', pk=project.pk, qr_code_id=qr_code.pk)


class ProjectQRCodeDeleteView(PermissionRequiredMixin, View):
    """Delete a QR code."""
    permission_required = 'projects.delete_projectqrcode'
    
    def post(self, request, pk, qr_code_id):
        project = get_object_or_404(Project, pk=pk)
        qr_code = get_object_or_404(ProjectQRCode, pk=qr_code_id, project=project)
        qr_code_name = qr_code.name
        qr_code.delete()
        
        messages.success(request, f'QR Code "{qr_code_name}" deleted successfully.')
        return redirect('projects:qrmanager', pk=project.pk)


class ProjectQRCodeScanView(View):
    """Track when a QR code is scanned."""
    
    def post(self, request, pk, qr_code_id):
        project = get_object_or_404(Project, pk=pk)
        qr_code = get_object_or_404(ProjectQRCode, pk=qr_code_id, project=project)
        
        # Increment scan count
        qr_code.scan_count += 1
        qr_code.save()
        
        return JsonResponse({'success': True, 'scan_count': qr_code.scan_count})


class ProjectKnowledgeBaseListView(PermissionRequiredMixin, generic.TemplateView):
    template_name = "projects/knowledge_base.html"
    permission_required = "projects.view_knowledgebase"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectKnowledgeBaseListView, self).dispatch(*args, **kwargs)

    def get(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        content_type = request.GET.get("content_type", "")
        title_suffix = "OHKR Knowledge" if content_type == "ohkr" else "Knowledge Base"
        create_url = None
        if request.user.has_perm("projects.add_knowledgebase"):
            create_url = reverse_lazy("projects:knowledge-base-create", kwargs={"pk": project.pk})
        if create_url and content_type:
            create_url = f"{create_url}?content_type={content_type}"
        context = {
            "title": f"{project.title} - {title_suffix}",
            "project": project,
            "content_type": content_type,
            "content_type_label": title_suffix,
            "create_knowledge_base_url": create_url,
            "breadcrumbs": [
                {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
                {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
                {"name": project.title, "url": reverse_lazy("projects:show", kwargs={"pk": project.pk})},
                {"name": title_suffix, "url": "#"},
            ],
            "links": build_project_workspace_links(request.user, project.pk),
        }
        return render(request, self.template_name, context)


class ProjectKnowledgeBaseCreateView(PermissionRequiredMixin, generic.TemplateView):
    template_name = "projects/knowledge_base_form.html"
    permission_required = "projects.add_knowledgebase"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectKnowledgeBaseCreateView, self).dispatch(*args, **kwargs)

    def get_context(self, request, project, form=None):
        content_type = request.GET.get("content_type") or request.POST.get("content_type") or ""
        initial = {"content_type": content_type} if content_type else None
        return {
            "title": "Create OHKR Knowledge" if content_type == "ohkr" else "Create Knowledge Base",
            "project": project,
            "form": form or KnowledgeBaseForm(project=project, initial=initial),
            "content_type": content_type,
            "submit_label": "Create",
            "breadcrumbs": [
                {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
                {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
                {"name": project.title, "url": reverse_lazy("projects:show", kwargs={"pk": project.pk})},
                {"name": "Knowledge Base", "url": reverse_lazy("projects:knowledge-base", kwargs={"pk": project.pk})},
                {"name": "Create", "url": "#"},
            ],
            "links": build_project_workspace_links(request.user, project.pk),
        }

    def get(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        return render(request, self.template_name, self.get_context(request, project))

    def post(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        form = KnowledgeBaseForm(request.POST, request.FILES, project=project)
        if form.is_valid():
            knowledge_base = form.save(commit=False)
            knowledge_base.project = project
            knowledge_base.created_by = request.user
            knowledge_base.updated_by = request.user
            knowledge_base.save()
            messages.success(request, "Knowledge base created successfully.")
            redirect_url = reverse_lazy("projects:knowledge-base", kwargs={"pk": project.pk})
            if knowledge_base.content_type == "ohkr":
                redirect_url = f"{redirect_url}?content_type=ohkr"
            return HttpResponseRedirect(redirect_url)

        messages.error(request, "Please correct the knowledge base errors below.")
        return render(request, self.template_name, self.get_context(request, project, form=form))


class ProjectKnowledgeBaseUpdateView(PermissionRequiredMixin, generic.TemplateView):
    template_name = "projects/knowledge_base_form.html"
    permission_required = "projects.change_knowledgebase"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectKnowledgeBaseUpdateView, self).dispatch(*args, **kwargs)

    def get_knowledge_base(self, project):
        return get_object_or_404(KnowledgeBase, pk=self.kwargs["kb_pk"], project=project)

    def get_context(self, request, project, knowledge_base, form=None):
        return {
            "title": "Edit Knowledge Base",
            "project": project,
            "knowledge_base": knowledge_base,
            "form": form or KnowledgeBaseForm(instance=knowledge_base, project=project),
            "submit_label": "Update",
            "breadcrumbs": [
                {"name": "Dashboard", "url": reverse_lazy("dashboard:summaries")},
                {"name": "Projects Directory", "url": reverse_lazy("projects:lists")},
                {"name": project.title, "url": reverse_lazy("projects:show", kwargs={"pk": project.pk})},
                {"name": "Knowledge Base", "url": reverse_lazy("projects:knowledge-base", kwargs={"pk": project.pk})},
                {"name": knowledge_base.title, "url": "#"},
            ],
            "links": build_project_workspace_links(request.user, project.pk),
        }

    def get(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        knowledge_base = self.get_knowledge_base(project)
        return render(
            request,
            self.template_name,
            self.get_context(request, project, knowledge_base),
        )

    def post(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        knowledge_base = self.get_knowledge_base(project)
        form = KnowledgeBaseForm(
            request.POST,
            request.FILES,
            instance=knowledge_base,
            project=project,
        )
        if form.is_valid():
            knowledge_base = form.save(commit=False)
            knowledge_base.updated_by = request.user
            knowledge_base.save()
            messages.success(request, "Knowledge base updated successfully.")
            redirect_url = reverse_lazy("projects:knowledge-base", kwargs={"pk": project.pk})
            if knowledge_base.content_type == "ohkr":
                redirect_url = f"{redirect_url}?content_type=ohkr"
            return HttpResponseRedirect(redirect_url)

        messages.error(request, "Please correct the knowledge base errors below.")
        return render(
            request,
            self.template_name,
            self.get_context(request, project, knowledge_base, form=form),
        )


class ProjectKnowledgeBaseDeleteView(PermissionRequiredMixin, generic.View):
    permission_required = "projects.delete_knowledgebase"

    @method_decorator(login_required)
    def dispatch(self, *args, **kwargs):
        return super(ProjectKnowledgeBaseDeleteView, self).dispatch(*args, **kwargs)

    def post(self, request, *args, **kwargs):
        project = get_accessible_project_or_404(request.user, kwargs["pk"])
        knowledge_base = get_object_or_404(
            KnowledgeBase,
            pk=kwargs["kb_pk"],
            project=project,
        )
        knowledge_base.delete()
        return JsonResponse(
            {"error": False, "success_msg": "Knowledge base deleted successfully."}
        )
