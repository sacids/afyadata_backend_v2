

import uuid
from django.db import models

# from django.contrib.gis.db import models  # Use GIS models

#from django.contrib.auth.models import User
from django.utils import timezone
from django.conf import settings
from django.contrib.auth.models import AbstractUser

from datetime import datetime


from django.contrib.auth.models import Group, Permission
from django.utils.translation import gettext_lazy as _


from django.contrib.auth import get_user_model

User = get_user_model()

from .qr_utils import generate_qr_string


import logging
logger = logging.getLogger(__name__)

# class User(AbstractUser):
#     # Override username field with no validators
#     username = models.CharField(
#         max_length=150,
#         unique=True,
#         validators=[],  # This removes all default restrictions
#         help_text='Required. Any characters allowed.'
#     )
    
#     # You can add custom fields here if needed
#     # bio = models.TextField(blank=True)
#     # birth_date = models.DateField(null=True, blank=True)
    
#     def __str__(self):
#         return self.username
    
    
# Create your models here.
class FormDataImportBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    form = models.ForeignKey("FormDefinition", on_delete=models.CASCADE, related_name="dataset_imports")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="dataset_imports")
    filename = models.CharField(max_length=255)
    definition_hash = models.CharField(max_length=64)
    dataset = models.JSONField(default=dict)
    configuration = models.JSONField(default=dict)
    source_records = models.JSONField(default=dict)
    status = models.CharField(max_length=20, default="uploaded")
    created_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "ad_form_data_import_batch"


class Tag(models.Model):
    """Model definition for tags"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=50)

    class Meta:
        """Meta definition for tags."""

        indexes = [models.Index(fields=["title"])]
        db_table = "ad_tags"
        managed = True
        app_label = "projects"
        verbose_name = "Tags"
        verbose_name_plural = "1. Tags"

    def __str__(self):
        return self.title


class Project(models.Model):
    """Model definition for project"""

    ACCESS_CHOICES = (
        ("private", "Private"),
        ("public", "Public"),
    )
    
    PROJECT_COLOR_CHOICES = [
        ("#C92A2A", "Deep Red"),
        ("#4C6EF5", "Indigo"),
        ("#0CA678", "Teal"),
        ("#5F3DC4", "Slate Blue"),
        ("#2B8A3E", "Forest Green"),
        ("#1971C2", "Ocean Blue"),
        ("#E67700", "Burnt Orange"),
        ("#862E9C", "Plum"),
        ("#186A73", "Petrol Blue"),
        ("#5C940D", "Olive"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(
        max_length=50, error_messages={"required": "Title is required"}
    )
    code = models.CharField(max_length=10, blank=True, null=True, unique=True)
    tags = models.ManyToManyField(Tag, blank=True)
    access = models.CharField(max_length=20, choices=ACCESS_CHOICES, default="private")
    auto_join = models.BooleanField(default=False)  # auto join the project
    accept_member = models.BooleanField(default=True)  # accept member
    accept_data = models.BooleanField(default=True)  # accept data or not
    active = models.BooleanField(default=True)  # active or not
    description = models.TextField(null=True, blank=True)
    project_image = models.ImageField(upload_to="project_images/", null=True, blank=True)
    project_color = models.CharField(
        max_length=7,
        choices=PROJECT_COLOR_CHOICES,
        default="#C92A2A",
        help_text="Primary theme color for this project"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="p_created_by",
        blank=True,
        null=True,
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="p_updated_by",
        blank=True,
        null=True,
    )
    deleted = models.BooleanField(default=False)

    class Meta:
        """Meta definition for form definition."""

        indexes = [models.Index(fields=["title", "code"])]
        db_table = "ad_projects"
        managed = True
        app_label = "projects"
        verbose_name = "Project"
        verbose_name_plural = "2. Projects"

    def __str__(self):
        return self.title if self.title else self.pk


class ProjectMember(models.Model):
    """Model definition for project members"""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project, related_name="members", on_delete=models.CASCADE
    )
    member = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    credibility_score = models.IntegerField(default=0)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """Meta definition for form definition."""

        indexes = [models.Index(fields=["project", "member"])]
        db_table = "ad_project_members"
        managed = True
        app_label = "projects"
        verbose_name = "Project Member"
        verbose_name_plural = "3. Project Members"

    def __str__(self):
        return self.project.title


class FormDefinition(models.Model):
    """Model definition for form_definition"""
    
    class FormRole(models.TextChoices):
        ROOT = "ROOT", "Root"
        CHILD = "CHILD", "Child"
        WORKFLOW = "WORKFLOW", "Workflow"
        CHANGE = "CHANGE", "Change Request"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(Project, related_name="forms", on_delete=models.CASCADE)
    form_id = models.TextField(null=True, blank=True)
    depends_on = models.IntegerField(default=0)
    title = models.CharField(
        max_length=100, error_messages={"required": "Title is required"}
    )
    version = models.CharField(max_length=20, null=True, blank=True)
    short_title = models.CharField(max_length=10, null=True, blank=True)
    code = models.IntegerField(
        unique=True,
        null=True,
        error_messages={
            "required": "Code is required",
            "unique": "Code must be unique",
        },
    )
    form_type = models.TextField(null=True, blank=True)
    icon_type = models.CharField(
        max_length=50, null=True, blank=True, default="entypo:clipboard"
    )
    is_root = models.BooleanField(default=False)
    
    form_role = models.CharField(
        max_length=20,
        choices=FormRole.choices,
        default=FormRole.ROOT,
        help_text="Defines if the form is a standalone Root, a sub-form Child, or a Workflow transition form"
    )
    
    form_actions = models.CharField(max_length=255, blank=True, null=True)
    form_category = models.TextField(null=True, blank=True)
    xlsform = models.FileField(
        upload_to="jform/defn/",
        max_length=100,
        null=True,
        blank=True,
        error_messages={"required": "Xform is required"},
    )
    form_defn = models.TextField(null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    short_description = models.CharField(max_length=100, null=True, blank=True)
    compulsory = models.IntegerField(default=0)
    children = models.CharField(max_length=100, null=True, blank=True)
    sort_order = models.IntegerField(default=0)
    active = models.IntegerField(default=1)
    response = models.CharField(max_length=200, null=True, blank=True)
    callback_url = models.URLField(null=True, blank=True)
    
    permitted_groups = models.ManyToManyField(
        Group,
        related_name="accessible_forms",
        blank=True,
        help_text="Groups with access to this form ",
    )
    allow_ohkr = models.BooleanField(default=False)
    enable_prevalence = models.BooleanField(default=False, verbose_name="Enable prevalence analysis")
    prevalence_config = models.JSONField(default=dict, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="f_created_by",
        blank=True,
        null=True,
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="f_updated_by",
        blank=True,
        null=True,
    )
    synced = models.IntegerField(default=0)

    @property
    def int_updated_at(self):
        return self.updated_at.strftime("%Y%m%d%H%M%S")

    class Meta:
        """Meta definition for form definition."""

        indexes = [models.Index(fields=["title", "code", "short_title"])]
        verbose_name = "Form definition"
        verbose_name_plural = "3. Form Definitions"
        db_table = "ad_form_definitions"
        
    def save(self, *args, **kwargs):
        # --- Mandatory: Update and Save Version ---
        self.version = datetime.now().strftime("%Y%m%d%H%M%S")
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title if self.title else str(self.pk)

class FormAttachment(models.Model):
    "Model attachment for form definition"

    TYPE_CHOICES = (
        ("image", "image"),
        ("json", "json"),
        ("csv", "csv"),
        ("xls", "xls"),
        ("pdf", "pdf"),
    )

    form = models.ForeignKey(
        FormDefinition, related_name="attachments", on_delete=models.CASCADE
    )
    title = models.CharField(max_length=150, blank=True, null=True)
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default="json")
    attachment = models.FileField(
        upload_to="uploads/form_attachments/", max_length=200, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """Meta definition for form attachment."""

        indexes = [models.Index(fields=["title"])]
        verbose_name = "Form attachment"
        verbose_name_plural = "4. Form Attachments"
        db_table = "ad_form_attachments"

    def __str__(self):
        return self.title if self.title else self.pk


class FormData(models.Model):
    """Model definition for form_data"""

    uuid = models.TextField(max_length=100, blank=True, null=True)
    original_uuid = models.TextField(max_length=100, blank=True, null=True)

    parent_id = models.TextField(max_length=100, blank=True, null=True)
    form = models.ForeignKey(
        FormDefinition, related_name="form_data", on_delete=models.CASCADE
    )
    title = models.CharField(max_length=150, blank=True, null=True)

    gps = models.CharField(max_length=150, blank=True, null=True)
    path = models.TextField(blank=True, null=True)
    form_data = models.JSONField(null=False)

    parent_match = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True
    )
    score = models.IntegerField(default=1)

    photo = models.FileField(
        upload_to="uploads/", max_length=200, null=True, blank=True
    )
    deleted = models.IntegerField(default=0)
    created_at = models.DateTimeField(null=False)  # app created date
    updated_at = models.DateTimeField(auto_now=True)  # app updated date
    last_updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        User, on_delete=models.DO_NOTHING, related_name="fd_created_by", null=True
    )
    created_by_name = models.TextField(blank=True, null=True)
    updated_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="fd_updated_by",
        blank=True,
        null=True,
    )
    last_updated_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="fd_last_updated_by",
        blank=True,
        null=True,
    )
    synced = models.IntegerField(default=0)

    push_status = models.BooleanField(default=False)
    response_id = models.TextField(max_length=200, blank=True, null=True)
    response_json = models.JSONField(null=True, blank=True)

   
    @property
    def int_updated_at(self):
        return self.updated_at.strftime("%Y%m%d%H%M%S")
    
    @property
    def lineage_uuid(self) -> str:
        """Stable identifier that survives clones. Use this as the log key."""
        return self.original_uuid or self.uuid

    @property
    def is_lineage_root(self) -> bool:
        return self.original_uuid in (None, "")
    

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

    class Meta:
        """Meta definition for form data."""

        indexes = [models.Index(fields=["uuid", "form", "created_at"])]
        verbose_name = "Form data"
        verbose_name_plural = "5. Form data"
        db_table = "ad_form_data"

    def __str__(self):
        """Unicode representation of form data."""
        return self.uuid
    
    
class FormDataFile(models.Model):
    """File attachments linked to a form data record."""

    FILE_TYPE_CHOICES = (
        ("image", "Image"),
        ("video", "Video"),
        ("other", "Other"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    form_data = models.ForeignKey(
        FormData,
        related_name="files",
        on_delete=models.CASCADE,
    )
    file = models.FileField(
        upload_to="uploads/",
        max_length=200,
    )
    file_type = models.CharField(
        max_length=20,
        choices=FILE_TYPE_CHOICES,
        default="image",
    )
    original_name = models.CharField(max_length=255, blank=True, null=True)
    field_name = models.CharField(max_length=100, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="fd_files_uploaded_by",
        blank=True,
        null=True,
    )
    response_json = models.JSONField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["form_data", "created_at"])]
        verbose_name = "Form data file"
        verbose_name_plural = "5. Form Data Files"
        db_table = "ad_form_data_files"

    def __str__(self):
        return self.original_name or str(self.id)


class FormDataFilter(models.Model):
    """Model definition for form data filter"""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    form = models.ForeignKey(FormDefinition, related_name="filters", on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    description = models.TextField(null=True, blank=True)
    filter_text = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    permitted_groups = models.ManyToManyField(
        Group,
        related_name="data_group_filters",
        blank=True,
        help_text="Groups with access to this filter ",
    )
    
    permitted_users = models.ManyToManyField(
        User,
        related_name="user_group_filters",
        blank=True,
        help_text="Users with access to this filter ",
    )

    class Meta:
        ordering = ["-created_at"]
        managed = True
        app_label = "projects"
        verbose_name = "Form Data Filter"
        verbose_name_plural = "6. Form Data Filters"

    def __str__(self):
        return self.name


class ProjectQRCode(models.Model):

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        "Project", on_delete=models.CASCADE, related_name="qr_codes"
    )
    name = models.CharField(max_length=150)
    description = models.TextField(null=True, blank=True)
    issued_to = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True
    )
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    scan_count = models.IntegerField(default=0)  # Track scans

    class Meta:
        ordering = ["-created_at"]
        managed = True
        app_label = "projects"
        verbose_name = "QR Code"
        verbose_name_plural = "4. QR Codes"

    def __str__(self):
        return self.name

    @property
    def is_valid(self):
        if not self.is_active:
            return False
        if self.expires_at and timezone.now() > self.expires_at:
            return False
        return True

    def get_qr_string(self, request, user=None):
        """Generate encrypted QR string for this code"""
        join_url = (
            settings.CURRENT_INSTANCE_EXTERNAL_URL
            + "/api/v1/project/"
            + str(self.project.id)
            + "/join/"
        )
        print('join_url:', join_url)
        expires_iso = self.expires_at.isoformat() if self.expires_at else ""
        return generate_qr_string(join_url, str(self.id), expires_iso)


class MatchingConfiguration(models.Model):
    """Stores the specific matching logic for a FormDefinition"""

    form_definition = models.OneToOneField(
        FormDefinition, on_delete=models.CASCADE, related_name="matching_config"
    )
    # Fields that MUST match exactly (e.g., ["species"])
    candidate_selection_fields = models.JSONField(default=list)
    # Max radius for candidate search in meters
    candidate_distance = models.FloatField(default=3000.0)
    # Time window for matching in hours
    time_window_hours = models.IntegerField(default=72)
    # Fields to calculate Jaccard similarity on (e.g., ["symptoms"])
    similarity_fields = models.JSONField(default=list)
    # Threshold to consider it the same incident (0.0 to 1.0)
    similarity_threshold = models.FloatField(default=0.7)

    def __str__(self):
        return f"Logic for {self.form_definition.title}"


class KnowledgeBase(models.Model):
    """Model definition for knowledge base"""

    CONTENT_TYPE_CHOICES = (
        ("general", "General"),
        ("ohkr", "OHKR"),
        ("response", "Response Guidance"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey("Project", on_delete=models.CASCADE, related_name="project_kb")
    form = models.ForeignKey(
        "FormDefinition",
        on_delete=models.CASCADE,
        related_name="knowledge_base",
        null=True,
        blank=True,
    )
    content_type = models.CharField(
        max_length=20,
        choices=CONTENT_TYPE_CHOICES,
        default="general",
    )
    disease = models.ForeignKey(
        "ohkr.Disease",
        on_delete=models.SET_NULL,
        related_name="project_knowledge",
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    photo = models.FileField(
        upload_to="assets/uploads/photo/",
        max_length=200,
        null=True,
        blank=True,
    )
    description = models.TextField(null=True, blank=True)
    language_code = models.CharField(max_length=10, null=True, blank=True)
    visible_in_mobile = models.BooleanField(default=True)
    active = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="kb_created_by",
        blank=True,
        null=True,
    )
    updated_by = models.ForeignKey(
        User,
        on_delete=models.DO_NOTHING,
        related_name="kb_updated_by",
        blank=True,
        null=True,
    )

    class Meta:
        """Meta definition for knowledge base."""
        indexes = [
            models.Index(fields=["title"]),
            models.Index(fields=["project", "content_type", "visible_in_mobile", "active"]),
            models.Index(fields=["project", "form", "content_type"]),
        ]
        db_table = "ad_knowledge_base"
        managed = True
        app_label = "projects"
        verbose_name = "Knowledge Base"
        verbose_name_plural = "7. Knowledge Bases"

    def __str__(self):
        return self.title


class ProjectCSVFile(models.Model):
    """CSV choice-list files attached to a project (ODK select_from_file)."""

    SOURCE_CHOICES = (("uploaded", "Uploaded"), ("generated", "Generated"))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        "Project", related_name="csv_files", on_delete=models.CASCADE
    )
    name = models.CharField(
        max_length=100,
        help_text="Identifier used in XLSForm, e.g. 'species_list' -> select_one_from_file species_list.csv",
    )
    title = models.CharField(max_length=150, blank=True)
    description = models.TextField(blank=True, null=True)

    source_type = models.CharField(max_length=20, choices=SOURCE_CHOICES, default="uploaded")
    file = models.FileField(upload_to="project_csv/", null=True, blank=True)

    # For generated files: describes what to query.
    # {
    #   "model": "form_data" | "knowledge_base" | "project_members",
    #   "form_uuid": "...",                       # optional filter
    #   "filters": {"status": "finalized"},       # optional filter
    #   "columns": [
    #     {"key": "uuid",                 "header": "name"},
    #     {"key": "form_data.species",    "header": "label"},
    #     {"key": "form_data.family",     "header": "family"}
    #   ]
    # }
    query_spec = models.JSONField(null=True, blank=True)

    last_generated_at = models.DateTimeField(null=True, blank=True)

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        User, on_delete=models.DO_NOTHING,
        related_name="csv_files_created", null=True, blank=True,
    )
    
    @property
    def version(self):
        """Timestamp-based version string. Bumps on every save (matches
        FormDefinition.int_updated_at convention)."""
        return self.updated_at.strftime("%Y%m%d%H%M%S") if self.updated_at else ""

    class Meta:
        db_table = "ad_project_csv_files"
        unique_together = [("project", "name")]
        indexes = [models.Index(fields=["project", "name", "is_active"])]
        verbose_name = "Project CSV File"

    def __str__(self):
        return f"{self.project_id}:{self.name}"










