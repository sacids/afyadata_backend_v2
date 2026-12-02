from django import forms
from django.forms import inlineformset_factory
from django.utils import timezone
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, Row, Column, Field
from .models import *
from apps.esb.models import FormPayloadConfig, FormPayloadFieldMap, FormValueMapping
from apps.ohkr.models import Disease, FormReaction, OHKRScore, ReactionAction, ReferenceData
from .prevalence_settings import PrevalenceSettingsMixin


class ProjectForm(forms.ModelForm):
    """
    A class to create form
    """

    def __init__(self, *args, **kwargs):
        super(ProjectForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium mb-2"

    class Meta:
        model = Project
        exclude = ["created_by", "updated_by", "deleted", "tags", "code"]

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "title",
                    "placeholder": "Write title...",
                    "required": "",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "description",
                    "placeholder": "Write short description...",
                    "rows": 2,
                }
            ),
            "access": forms.Select(
                attrs={
                    "class": (
                        "w-full text-sm leading-tight "
                        "h-10 "
                        "bg-white "
                        "border border-gray-300 "
                        "rounded-md "
                        "px-3 pr-10 "
                        "text-gray-700 "
                        "appearance-none "
                        "bg-none "
                    ),
                    "id": "access",
                }
            ),
            "auto_join": forms.CheckboxInput(
                attrs={"class": "font-normal text-sm rounded-md", "id": "auto_join"}
            ),
            "accept_member": forms.CheckboxInput(
                attrs={"class": "font-normal text-sm rounded-md", "id": "auto_member"}
            ),
            "accept_data": forms.CheckboxInput(
                attrs={"class": "font-normal text-sm rounded-md", "id": "auto_data"}
            ),
        }


class SurveyAddForm(PrevalenceSettingsMixin, forms.ModelForm):
    """
    A class to create form
    """

    def __init__(self, *args, **kwargs):
        project = kwargs.pop("project", None)
        super(SurveyAddForm, self).__init__(*args, **kwargs)
        self.fields["xlsform"].required = True
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium mb-2"
        self.fields["children"] = forms.MultipleChoiceField(
            required=False,
            label="Children Forms",
            choices=[],
            widget=forms.SelectMultiple(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "children",
                    "data-placeholder": "Select child forms...",
                }
            ),
        )

        if project:
            child_choices = [
                (
                    str(form.code),
                    f"{form.code} - {form.title}",
                )
                for form in FormDefinition.objects.filter(project=project)
                .exclude(code__isnull=True)
                .order_by("code", "title")
            ]
            self.fields["children"].choices = child_choices

        current_children = getattr(self.instance, "children", None)
        if current_children and not self.is_bound:
            self.initial["children"] = [
                child.strip() for child in current_children.split(",") if child.strip()
            ]

    class Meta:
        model = FormDefinition
        fields = [
            "title",
            "short_title",
            "code",
            "icon_type",
            "is_root",
            "children",
            "xlsform",
            "description",
            "enable_prevalence",
        ]

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "title",
                    "placeholder": "Write title...",
                    "required": "",
                }
            ),
            "short_title": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "short_title",
                    "placeholder": "Write short title...",
                    "required": "",
                }
            ),
            "code": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "code",
                    "placeholder": "Write code...",
                    "required": "",
                }
            ),
            "icon_type": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "icon_type",
                    "placeholder": "Write icon for app display...",
                }
            ),
            "is_root": forms.CheckboxInput(
                attrs={"class": "font-normal text-sm rounded-md", "id": "is_root"}
            ),
            "xlsform": forms.FileInput(
                attrs={
                    "class": "block w-full border border-gray-200 focus:ring-gray-200 focus:ring-2 focus:outline-none focus:ring-offset-2 dark:focus:ring-offset-gray-800 dark:focus:ring-white dark:focus:ring-2 rounded-md text-sm px-3 py-1",
                    "accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/vnd.ms-excel",
                    "required": "",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "description",
                    "placeholder": "Write description...",
                    "rows": 2,
                }
            ),
        }

    def clean_children(self):
        children = self.cleaned_data.get("children") or []
        return ",".join(children)


class SurveyUpdateForm(PrevalenceSettingsMixin, forms.ModelForm):
    """
    A class to edit form
    """

    def __init__(self, *args, **kwargs):
        project = kwargs.pop("project", None)
        super(SurveyUpdateForm, self).__init__(*args, **kwargs)
        self.fields["xlsform"].widget.attrs.pop("required", None)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium mb-2"
        self.fields["children"] = forms.MultipleChoiceField(
            required=False,
            label="Children Forms",
            choices=[],
            widget=forms.SelectMultiple(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "children",
                    "data-placeholder": "Select child forms...",
                }
            ),
        )

        if project:
            child_queryset = FormDefinition.objects.filter(project=project).exclude(
                code__isnull=True
            )
            if self.instance.pk:
                child_queryset = child_queryset.exclude(pk=self.instance.pk)
            self.fields["children"].choices = [
                (str(form.code), f"{form.code} - {form.title}")
                for form in child_queryset.order_by("code", "title")
            ]

        current_children = getattr(self.instance, "children", None)
        if current_children and not self.is_bound:
            self.initial["children"] = [
                child.strip() for child in current_children.split(",") if child.strip()
            ]

    class Meta:
        model = FormDefinition
        fields = [
            "title",
            "short_title",
            "icon_type",
            "is_root",
            "children",
            "xlsform",
            "response",
            "description",
            "enable_prevalence",
        ]
        tailwind_css = "text-xs rounded-md"

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "title",
                    "placeholder": "Write title...",
                    "required": "",
                }
            ),
            "short_title": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "short_title",
                    "placeholder": "Write short title...",
                    "required": "",
                }
            ),
            "icon_type": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "icon_type",
                    "placeholder": "Write icon for app display...",
                }
            ),
            "is_root": forms.CheckboxInput(
                attrs={"class": "font-normal text-sm rounded-md", "id": "is_root"}
            ),
            "sort_order": forms.NumberInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "sort_order",
                    "required": "",
                }
            ),
            "xlsform": forms.FileInput(
                attrs={
                    "class": "block w-full border border-gray-200 focus:ring-gray-200 focus:ring-2 focus:outline-none focus:ring-offset-2 dark:focus:ring-offset-gray-800 dark:focus:ring-white dark:focus:ring-2 rounded-md text-sm px-3 py-1",
                    "accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/vnd.ms-excel",
                    "required": "",
                }
            ),
            "response": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "response",
                    "placeholder": "Write default response...",
                }
            ),
            "short_description": forms.Textarea(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "short_description",
                    "placeholder": "Write short description...",
                    "rows": 1,
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "description",
                    "placeholder": "Write description...",
                    "rows": 2,
                }
            ),
        }

    def clean_children(self):
        children = self.cleaned_data.get("children") or []
        return ",".join(children)


class SurveyAttachmentForm(forms.ModelForm):
    """
    A class to create attachment
    """

    def __init__(self, *args, **kwargs):
        super(SurveyAttachmentForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium mb-2"

    class Meta:
        model = FormAttachment
        fields = ["title", "type", "attachment"]

        widgets = {
            "title": forms.TextInput(
                attrs={
                    "class": "font-normal text-sm rounded-md",
                    "id": "title",
                    "placeholder": "Write attachment title...",
                    "required": "",
                }
            ),
            "type": forms.Select(
                attrs={"class": "font-normal text-sm rounded-md", "id": "children"}
            ),
            "attachment": forms.FileInput(
                attrs={
                    "class": "block w-full border border-gray-200 focus:ring-gray-200 focus:ring-2 focus:outline-none focus:ring-offset-2 dark:focus:ring-offset-gray-800 dark:focus:ring-white dark:focus:ring-2 rounded-md text-sm px-3 py-1",
                    "required": "",
                }
            ),
        }


class FormPayloadConfigForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(FormPayloadConfigForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium"

    class Meta:
        model = FormPayloadConfig
        fields = ["endpoint", "method", "headers", "is_active"]
        widgets = {
            "endpoint": forms.URLInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "placeholder": "https://api.example.com/endpoint",
                }
            ),
            "method": forms.Select(
                choices=[("POST", "POST"), ("PUT", "PUT"), ("PATCH", "PATCH")],
                attrs={"class": "w-full font-normal text-sm rounded-md"},
            ),
            "headers": forms.Textarea(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "rows": 2,
                    "placeholder": '{"Authorization": "Bearer ..."}',
                }
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "rounded-md"}),
        }

    def clean_headers(self):
        headers = self.cleaned_data.get("headers") or {}
        if headers and not isinstance(headers, dict):
            raise forms.ValidationError("Headers must be a valid JSON object.")
        return headers


class FormPayloadFieldMapForm(forms.ModelForm):
    class Meta:
        model = FormPayloadFieldMap
        fields = [
            "payload_field",
            "form_data_path",
            "default_value",
            # "required",
            "transform",
        ]
        widgets = {
            "payload_field": forms.TextInput(
                attrs={"class": "w-full font-normal text-sm rounded-md", "placeholder": "payload_field"}
            ),
            "form_data_path": forms.TextInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "placeholder": "form_path...",
                }
            ),
            "default_value": forms.TextInput(
                attrs={"class": "w-full font-normal text-sm rounded-md", "placeholder": "default_value"}
            ),
            # "required": forms.CheckboxInput(attrs={"class": "rounded-md"}),
            "transform": forms.Select(attrs={"class": "w-full font-normal text-sm rounded-md"}),
        }


FormPayloadFieldMapFormSet = inlineformset_factory(
    FormPayloadConfig,
    FormPayloadFieldMap,
    form=FormPayloadFieldMapForm,
    extra=1,
    can_delete=True,
)


class FormValueMappingForm(forms.ModelForm):
    class Meta:
        model = FormValueMapping
        fields = ["entity_type", "source_value", "target_value"]
        widgets = {
            "entity_type": forms.Select(attrs={"class": "w-full font-normal text-sm rounded-md"}),
            "source_value": forms.TextInput(
                attrs={"class": "w-full font-normal text-sm rounded-md", "placeholder": "source value"}
            ),
            "target_value": forms.TextInput(
                attrs={"class": "w-full font-normal text-sm rounded-md", "placeholder": "target value"}
            ),
        }


FormValueMappingFormSet = inlineformset_factory(
    FormPayloadConfig,
    FormValueMapping,
    form=FormValueMappingForm,
    extra=1,
    can_delete=True,
)


class FormReactionForm(forms.ModelForm):
    actions = forms.ModelMultipleChoiceField(
        queryset=ReactionAction.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Reaction Actions",
    )

    def __init__(self, *args, **kwargs):
        super(FormReactionForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium"
        self.fields["actions"].queryset = ReactionAction.objects.order_by("action_type", "action_name")

    class Meta:
        model = FormReaction
        fields = ["rule_name", "condition", "priority", "is_active", "actions"]
        widgets = {
            "rule_name": forms.TextInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "placeholder": "e.g. High Mortality Alert",
                }
            ),
            "condition": forms.Textarea(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "rows": 4,
                    "placeholder": "e.g. ${number_dead} > 10",
                }
            ),
            "priority": forms.NumberInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "min": 0,
                }
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "rounded-md"}),
        }


class OHKRScoreForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        self.survey = kwargs.pop("survey", None)
        super(OHKRScoreForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium"

        self.fields["disease"].queryset = Disease.objects.order_by("name")
        reference_queryset = ReferenceData.objects.none()
        if self.survey:
            reference_queryset = ReferenceData.objects.filter(form=self.survey)

        self.fields["specie"].queryset = reference_queryset.filter(rd_type="specie").order_by("name")
        self.fields["clinical_sign"].queryset = reference_queryset.filter(rd_type="clinical_sign").order_by("name")

    class Meta:
        model = OHKRScore
        fields = ["disease", "specie", "clinical_sign", "score"]
        widgets = {
            "disease": forms.Select(
                attrs={
                    "class": "ohkr-score-select w-full font-normal text-sm rounded-md",
                    "data-placeholder": "Search disease...",
                }
            ),
            "specie": forms.Select(
                attrs={
                    "class": "ohkr-score-select w-full font-normal text-sm rounded-md",
                    "data-placeholder": "Search species...",
                }
            ),
            "clinical_sign": forms.Select(
                attrs={
                    "class": "ohkr-score-select w-full font-normal text-sm rounded-md",
                    "data-placeholder": "Search clinical sign...",
                }
            ),
            "score": forms.NumberInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "min": 0,
                    "placeholder": "0",
                }
            ),
        }

    def clean(self):
        cleaned_data = super().clean()
        disease = cleaned_data.get("disease")
        specie = cleaned_data.get("specie")
        clinical_sign = cleaned_data.get("clinical_sign")

        if disease and specie and clinical_sign:
            exists = OHKRScore.objects.filter(
                disease=disease,
                specie=specie,
                clinical_sign=clinical_sign,
            )
            if self.instance.pk:
                exists = exists.exclude(pk=self.instance.pk)
            if exists.exists():
                raise forms.ValidationError(
                    "An OHKR score already exists for this disease, species, and clinical sign."
                )

        return cleaned_data


class ProjectQRCodeForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super(ProjectQRCodeForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium"

    class Meta:
        model = ProjectQRCode
        fields = ["name", "description", "is_active", "expires_at"]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-xl",
                    "placeholder": "e.g. Animal clinical qrcode",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "w-full font-normal text-sm rounded-xl",
                    "rows": 3,
                    "placeholder": "Optional note about where or how this QR code is used",
                }
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "rounded"}),
            "expires_at": forms.DateTimeInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-xl",
                    "type": "datetime-local",
                },
                format="%Y-%m-%dT%H:%M",
            ),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Name is required.")
        return name

    def clean(self):
        cleaned_data = super().clean()
        expires_at = cleaned_data.get("expires_at")
        if expires_at and expires_at <= timezone.now():
            self.add_error("expires_at", "Expiry must be in the future.")
        return cleaned_data


class KnowledgeBaseForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        project = kwargs.pop("project", None)
        super(KnowledgeBaseForm, self).__init__(*args, **kwargs)
        self.helper = FormHelper()
        self.helper.form_show_labels = True
        self.helper.label_class = "text-gray-700 text-xs font-medium"
        form_queryset = FormDefinition.objects.none()
        if project:
            form_queryset = FormDefinition.objects.filter(project=project).order_by("title")
        elif self.instance and self.instance.pk and self.instance.project_id:
            form_queryset = FormDefinition.objects.filter(project=self.instance.project).order_by("title")
        self.fields["form"].queryset = form_queryset
        self.fields["form"].empty_label = "Project-wide knowledge"

        disease_queryset = Disease.objects.filter(active=True)
        if self.instance and self.instance.pk and self.instance.disease_id:
            disease_queryset = disease_queryset | Disease.objects.filter(pk=self.instance.disease_id)
        self.fields["disease"].queryset = disease_queryset.distinct().order_by("name")
        self.fields["disease"].empty_label = "No disease linked"

    class Meta:
        model = KnowledgeBase
        fields = [
            "content_type",
            "form",
            "disease",
            "title",
            "photo",
            "description",
            "language_code",
            "display_order",
            "visible_in_mobile",
            "active",
        ]
        widgets = {
            "content_type": forms.Select(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                }
            ),
            "form": forms.Select(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                }
            ),
            "disease": forms.Select(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                }
            ),
            "title": forms.TextInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "placeholder": "Knowledge base title",
                }
            ),
            "photo": forms.FileInput(
                attrs={
                    "class": "block w-full rounded-md border border-gray-200 px-3 py-2 text-sm",
                    "accept": "image/*",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "rows": 5,
                    "placeholder": "Write guidance, response notes, or supporting project knowledge...",
                }
            ),
            "language_code": forms.TextInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "placeholder": "Example: en, sw, fr",
                }
            ),
            "display_order": forms.NumberInput(
                attrs={
                    "class": "w-full font-normal text-sm rounded-md",
                    "min": 0,
                }
            ),
            "visible_in_mobile": forms.CheckboxInput(
                attrs={"class": "rounded border-stone-300 text-red-800 focus:ring-red-700"}
            ),
            "active": forms.CheckboxInput(
                attrs={"class": "rounded border-stone-300 text-red-800 focus:ring-red-700"}
            ),
        }

    def clean_title(self):
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise forms.ValidationError("Title is required.")
        return title

    def clean(self):
        cleaned_data = super().clean()
        content_type = cleaned_data.get("content_type")
        disease = cleaned_data.get("disease")
        if content_type != "ohkr" and disease:
            self.add_error("disease", "Disease can only be linked to OHKR knowledge.")
        return cleaned_data
