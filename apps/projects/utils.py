import json
import base64
import calendar
import mimetypes
import random
import string
import logging
import uuid
import tempfile
import re
from datetime import date, datetime
from django.http import JsonResponse
import os
import requests
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile, File
from django.conf import settings


logger = logging.getLogger(__name__)


from .models import FormDefinition, FormData, MatchingConfiguration, ProjectQRCode, FormDataFilter
from django.utils.dateformat import DateFormat

from django.db.models import Q, F
import operator
from functools import reduce
import ast
from django.core.serializers.json import DjangoJSONEncoder
from ajax_datatable.views import AjaxDatatableView
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Case, Value, When, CharField


from django.contrib.gis.measure import D
from django.utils import timezone
from datetime import timedelta

#Users
from django.contrib.auth import get_user_model
User = get_user_model()


class FormDataAjaxDatatableView(AjaxDatatableView):
    model = FormData

    @method_decorator(csrf_exempt)
    def dispatch(self, *args, **kwargs):
        return super(FormDataAjaxDatatableView, self).dispatch(*args, **kwargs)

    def post(self, request, *args, **kwargs):
        """AJAX endpoint for DataTables with foreign key support"""
        # Get DataTables parameters
        start = int(request.POST.get("start", 0))
        length = int(request.POST.get("length", 10))
        draw = int(request.POST.get("draw", 1))
        search_val = request.POST.get("search[value]")
        sort_col = int(request.POST.get("order[0][column]", 0))
        sort_dir = request.POST.get("order[0][dir]", "asc")

        pk = kwargs["pk"]

        # Get form definition and columns
        aDefn = FormDefinition.objects.get(id=pk)
        cols = get_table_config(aDefn.form_defn)

        # form definition
        jForm = json.loads(aDefn.form_defn)
        dalili_fields = ["dalili", "dalil_mfugo"]
        dalili_map = {}
        for field in dalili_fields:
            tmp = build_option_map(jForm, field, lang="Swahili (sw)")
            if tmp:
                dalili_map.update(tmp)

        # Get all foreign key field names
        fk_fields = [
            f.name
            for f in FormData._meta.get_fields()
            if f.is_relation and f.many_to_one and f.concrete
        ]

        # Base queryset with select_related for foreign keys
        adata = (
            FormData.objects.filter(form_id=pk)
            .order_by("-created_at")
            .select_related(*fk_fields)
        )

        # Apply search
        if search_val:
            or_filter = []
            for field_name in cols:
                if field_name in [f.name for f in FormData._meta.fields]:
                    or_filter.append(Q(**{f"{field_name}__icontains": search_val}))
                else:
                    or_filter.append(
                        Q(**{f"form_data__{field_name}__icontains": search_val})
                    )
            adata = adata.filter(reduce(operator.or_, or_filter))

        # Apply date range filtering
        min_date = request.POST.get("min_date")
        max_date = request.POST.get("max_date")
        if min_date:
            adata = adata.filter(
                created_on__gte=datetime.strptime(min_date, "%Y-%m-%d")
            )
        if max_date:
            adata = adata.filter(
                created_on__lte=datetime.strptime(max_date, "%Y-%m-%d")
            )

        # Apply sorting
        if sort_col < len(cols):
            sort_field = get_key_at_index(cols, sort_col)

            if sort_field in [f.name for f in FormData._meta.fields]:
                # Regular model field sorting
                sort_expr = F(sort_field)
                if sort_dir == "desc":
                    adata = adata.order_by(sort_expr.desc(nulls_last=True))
                else:
                    adata = adata.order_by(sort_expr.asc(nulls_first=True))
            else:
                # JSON field sorting
                # if sort_dir == "desc":
                #     sd = "-" + "form_data__" + sort_field
                # else:
                #     sd = "form_data__" + sort_field

                # adata = adata.order_by(sd)
                sort_case = Case(
                    *[When(form_data__has_key=sort_field, then=Value(1))],
                    default=Value(0),
                    output_field=CharField(),
                )

                if sort_dir == "desc":
                    adata = adata.annotate(sort_present=sort_case).order_by(
                        "-sort_present", f"-form_data__{sort_field}"
                    )
                else:
                    adata = adata.annotate(sort_present=sort_case).order_by(
                        "sort_present", f"form_data__{sort_field}"
                    )

        # Get counts
        records_total = FormData.objects.filter(form_id=pk).count()
        records_filtered = adata.count()

        # Apply pagination
        paginated_data = adata[start : start + length]

        # Prepare response data
        final_data = []

        for record in paginated_data:
            try:
                form_data = record.form_data if record.form_data else {}
            except json.JSONDecodeError:
                form_data = {}

            row = [record.id]

            for field_name in cols:
                if field_name in fk_fields:
                    # Handle foreign key fields
                    related_obj = getattr(record, field_name)
                    row.append(str(related_obj) if related_obj else "")
                elif field_name == "dalili" or field_name == "dalil_mfugo" or field_name == "symptoms":
                    # Handle dalili field
                    codes = normalize_select_multiple(
                        form_data.get("dalili") or form_data.get("symptoms", []) or form_data.get("dalil_mfugo", [])
                    )
                    labels = [
                        dalili_map.get(code, code) for code in codes
                    ]  # fallback to code if missing
                    row.append(", ".join(labels))
                    # row.append("Label" if form_data.get("dalili", "") == "1" else "")
                elif hasattr(record, field_name):
                    # Regular model fields
                    row.append(str(getattr(record, field_name)))
                else:
                    # JSON fields
                    value = str(form_data.get(field_name, ""))

                    # Check if it's an image
                    if value.lower().endswith(
                        (".png", ".jpg", ".jpeg", ".gif", ".webp")
                    ):
                        image_url = f"{settings.MEDIA_URL}uploads/{value}"
                        img_tag = f'<img src="{image_url}" alt="{field_name}" style="max-height: 50px; max-width: 50px;" />'
                        row.append(img_tag)
                    else:
                        row.append(value)

            # Add metadata
            row.extend(
                [
                    (
                        record.created_at.strftime("%Y-%m-%d %H:%M:%S")
                        if record.created_at
                        else ""
                    ),
                    (
                        f"{record.created_by.first_name} {record.created_by.last_name}".strip()
                        if record.created_by
                        else ""
                    ),
                    record.created_by.username if record.created_by else "",
                ]
            )
            final_data.append(row)

        return JsonResponse(
            {
                "draw": draw,
                "recordsTotal": records_total,
                "recordsFiltered": records_filtered,
                "data": final_data,
            },
            encoder=DjangoJSONEncoder,
        )


def get_key_at_index(dictionary, n):
    for i, key in enumerate(dictionary.keys()):
        if i == n:
            return key
    raise IndexError(f"Dictionary index {n} out of range (size: {len(dictionary)})")


def get_table_header(jform, lang=None):
    header = {}
    for item in jform["pages"]:
        if item["type"] == "group":
            for k, v in item["fields"][0].items():
                label = get_localized_label(v, lang=lang, jform=jform)
                header[k] = label
    return header


def get_table_header_name(jform):
    names = {}
    for item in jform["pages"]:
        if item["type"] == "group":
            for k, v in item["fields"][0].items():
                tb_name = v.get("name")
                names[k] = tb_name
    return names


def get_field_option_maps(jform, lang=None):
    option_maps = {}
    if not isinstance(jform, dict):
        return option_maps

    for page in jform.get("pages", []):
        if page.get("type") != "group":
            continue

        fields = page.get("fields", [])
        if isinstance(fields, dict):
            fields = [fields]

        for field_group in fields:
            if not isinstance(field_group, dict):
                continue

            for field_key, field_config in field_group.items():
                options = field_config.get("options", [])
                if not options:
                    continue

                option_map = {
                    str(option.get("name")): get_localized_label(
                        option,
                        lang=lang,
                        jform=jform,
                    )
                    or str(option.get("name"))
                    for option in options
                    if option.get("name") is not None
                }
                option_maps[field_key] = option_map

                field_name = field_config.get("name")
                if field_name:
                    option_maps[field_name] = option_map

    return option_maps


def get_table_config(jForm):
    """
    Extract table configuration from form definition.
    Handles both string JSON and already-parsed dict input.
    """
    config = {}

    # If jForm is a string, parse it to dict
    if isinstance(jForm, str):
        try:
            jForm = json.loads(jForm)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON format: {str(e)}")

    # Ensure we have the expected structure
    if not isinstance(jForm, dict) or "pages" not in jForm:
        raise ValueError("Invalid form definition format")

    # Process pages
    for item in jForm["pages"]:
        if item.get("type") == "group" and "fields" in item and item["fields"]:
            # Handle both list of fields and direct field dictionary
            fields = (
                item["fields"][0]
                if isinstance(item["fields"], list)
                else item["fields"]
            )

            for field_name, field_config in fields.items():
                config[field_name] = {
                    "type": field_config.get("type"),
                    "label": field_config.get("label"),
                    "required": field_config.get("required"),
                    "options": field_config.get("options", []),
                    # Add other relevant field properties
                }

    return config


def load_json(json_data):
    """Load and parse JSON data."""
    try:
        data = json.loads(json_data)
        return data
    except json.JSONDecodeError as e:
        print(f"Error loading JSON: {e}")
        return None


def get_form_language(jform, fallback="English (en)"):
    """Resolve the active language from form metadata."""
    if not isinstance(jform, dict):
        return fallback

    meta = jform.get("meta", {})
    language = meta.get("default_language")
    languages = jform.get("languages", [])

    if language:
        return language

    if fallback in languages:
        return fallback

    if languages:
        return languages[0]

    return fallback


def get_localized_label(obj, lang=None, jform=None, fallback="English (en)"):
    """Return the best label for a field/group using language-aware fallbacks."""
    if not isinstance(obj, dict):
        return None

    resolved_lang = lang or get_form_language(jform, fallback=fallback)
    candidates = []

    if resolved_lang:
        candidates.append(f"label::{resolved_lang}")

    default_lang = None
    if isinstance(jform, dict):
        default_lang = jform.get("meta", {}).get("default_language")
        if default_lang and default_lang != resolved_lang:
            candidates.append(f"label::{default_lang}")

    if fallback and fallback not in {resolved_lang, default_lang}:
        candidates.append(f"label::{fallback}")

    candidates.extend(["label", "label::Default"])

    for key in candidates:
        value = obj.get(key)
        if value:
            return value

    return obj.get("name")


def get_localized_form_title(jform, lang=None, fallback="English (en)"):
    """Return a localized form title from form metadata."""
    if not isinstance(jform, dict):
        return None

    meta = jform.get("meta", {})
    resolved_lang = lang or get_form_language(jform, fallback=fallback)

    title_candidates = []
    if resolved_lang:
        title_candidates.append(f"title::{resolved_lang}")
        title_candidates.append(f"form_title::{resolved_lang}")

    default_lang = meta.get("default_language")
    if default_lang and default_lang != resolved_lang:
        title_candidates.append(f"title::{default_lang}")
        title_candidates.append(f"form_title::{default_lang}")

    if fallback and fallback not in {resolved_lang, default_lang}:
        title_candidates.append(f"title::{fallback}")
        title_candidates.append(f"form_title::{fallback}")

    title_candidates.extend(["title", "form_title"])

    for key in title_candidates:
        value = meta.get(key)
        if value:
            return value

    return None


def get_page_headers(jform, lang=None):
    """Return localized page/group headers keyed by page name."""
    headers = {}
    if not isinstance(jform, dict):
        return headers

    for item in jform.get("pages", []):
        if item.get("type") != "group":
            continue
        headers[item.get("name")] = get_localized_label(item, lang=lang, jform=jform)

    return headers


def save_uploaded_images(files, upload_subdir):
    """
    Saves uploaded image files from a MultiValueDict (like request.FILES)
    into the specified upload directory.
    """
    saved_paths = {}

    for key in sorted(files.keys()):
        file_list = files.getlist(key)
        saved_paths[key] = []

        for file in file_list:
            filename = file.name
            full_path = os.path.join(upload_subdir, filename)

            # Save file
            path = default_storage.save(full_path, ContentFile(file.read()))
            saved_paths[key].append(path)

    return saved_paths


def snapshot_uploaded_files(files):
    """
    Spool uploaded files to temporary storage so the request can finish quickly
    and Celery can persist them later.
    """
    snapshots = []

    for key in sorted(files.keys()):
        for file in files.getlist(key):
            suffix = os.path.splitext(file.name or "")[1]
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp_file:
                for chunk in file.chunks():
                    tmp_file.write(chunk)

            snapshots.append(
                {
                    "field_name": key,
                    "filename": file.name,
                    "content_type": getattr(file, "content_type", None),
                    "temp_path": tmp_file.name,
                }
            )

    return snapshots


def infer_uploaded_file_type(content_type=None, filename=None):
    if content_type:
        lowered = str(content_type).lower()
        if lowered.startswith("image/"):
            return "image"
        if lowered.startswith("video/"):
            return "video"

    guessed_type, _ = mimetypes.guess_type(filename or "")
    if guessed_type:
        if guessed_type.startswith("image/"):
            return "image"
        if guessed_type.startswith("video/"):
            return "video"

    return "other"


def save_uploaded_file_snapshots(file_snapshots, upload_subdir):
    """
    Persist previously captured uploaded file snapshots.
    """
    saved_files = []

    for item in file_snapshots:
        field_name = item["field_name"]
        original_name = item["filename"]
        base_name = os.path.basename(original_name or "upload.bin")
        unique_name = f"{uuid.uuid4().hex}_{base_name}"
        full_path = os.path.join(upload_subdir, unique_name)

        if item.get("temp_path"):
            temp_path = item["temp_path"]
            try:
                with open(temp_path, "rb") as tmp_file:
                    path = default_storage.save(
                        full_path, File(tmp_file, name=unique_name)
                    )
            finally:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
        else:
            # Backward compatibility for older queued payloads.
            content = base64.b64decode(item["content_b64"])
            path = default_storage.save(full_path, ContentFile(content))

        saved_files.append(
            {
                "field_name": field_name,
                "original_name": original_name,
                "content_type": item.get("content_type"),
                "file_type": infer_uploaded_file_type(
                    content_type=item.get("content_type"),
                    filename=original_name,
                ),
                "path": path,
            }
        )

    return saved_files


def handle_uploaded_file(f):
    """handle upload of a file"""
    with open("uploads/" + f.name, "wb+") as destination:
        for chunk in f.chunks():
            destination.write(chunk)

    return f.name


def generate_code(length=5):
    """Generate a random code"""
    chars = string.ascii_uppercase + string.digits
    return "".join(random.choices(chars, k=length))


def generate_unique_code(model, field="code", length=5):
    while True:
        code = generate_code(length)
        if not model.objects.filter(**{field: code}).exists():
            return code


def build_option_map(jform: dict, field_name: str, lang="Swahili (sw)"):
    label_key = f"label::{lang}"
    for page in jform.get("pages", []):
        for field_group in page.get("fields", []):
            if field_name in field_group:
                field = field_group[field_name]
                options = field.get("options", [])
                return {
                    opt["name"]: (
                        opt.get(label_key)
                        or opt.get("label::English (en)")
                        or opt["name"]
                    )
                    for opt in options
                }
    return {}


def normalize_select_multiple(val):
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        # if stored as JSON list string: '["A02","A08"]'
        if s.startswith("["):
            try:
                return json.loads(s)
            except Exception:
                pass
        # ODK style: "A02 A08"
        return s.split()
    return []


def map_codes_to_labels(val, option_map: dict):
    codes = normalize_select_multiple(val)
    return [option_map.get(code, code) for code in codes]


def push_project_to_hub(project):
    """
    Sends project details to the Central Hub.
    """
    headers = {
        "X-Api-Key": settings.AFYADATA_HUB_API_KEY,
        "Content-Type": "application/json",
    }

    payload = {
        "title": project.title,
        "description": project.description,
        "instance_url": settings.CURRENT_INSTANCE_EXTERNAL_URL,
        "remote_project_id": str(project.id),
        "is_active": project.active,
    }

    try:
        response = requests.post(
            settings.AFYADATA_HUB_URL, json=payload, headers=headers, timeout=10
        )
        #print(settings.AFYADATA_HUB_URL)
        #print(headers)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        # Log error but don't crash the user's save process
        print(f"Failed to sync with Hub: {e}")
        return None
    
    
    
    


# QR LOGIC




# MATCHING LOGIC
def calculate_jaccard(list1, list2):
    if not list1 or not list2: return 0
    set1, set2 = set(list1), set(list2)
    intersection = len(set1.intersection(set2))
    union = len(set1.union(set2))
    return intersection / union if union > 0 else 0


def find_incident_match(new_instance):
    """
    Finds a matching incident using PostGIS spatial lookups.
    """
    try:
        config = new_instance.form.matching_config
    except Exception: # If no config exists, skip matching
        return None

    if not new_instance.gps:
        return None

    # Define time and distance constraints
    time_limit = timezone.now() - timedelta(hours=config.time_window_hours)
    
    # 1. Candidate Selection (Blocking)
    # This query uses the PostGIS spatial index on the 'gps' field
    candidates = FormData.objects.filter(
        form=new_instance.form,
        submitted_at__gte=time_limit,
        parent_match__isnull=True,  # Match against 'root' reports
        gps__distance_lte=(new_instance.gps, D(m=config.candidate_distance))
    ).exclude(uuid=new_instance.uuid)

    # 2. Refine by Dynamic Candidate Fields (e.g., species)
    for field in config.candidate_selection_fields:
        val = new_instance.form_data.get(field)
        if val:
            candidates = candidates.filter(**{f'form_data__{field}': val})

    # 3. Similarity Check
    for candidate in candidates:
        scores = []
        for sim_field in config.similarity_fields:
            new_vals = new_instance.form_data.get(sim_field, [])
            old_vals = candidate.form_data.get(sim_field, [])
            scores.append(calculate_jaccard(new_vals, old_vals))
        
        if scores and (sum(scores) / len(scores)) >= config.similarity_threshold:
            return candidate.uuid # Return the original_uuid to link them
            
    return None


# Form Data Filters
def filter_has_created_by_value(filter_text: str, user_id: int) -> bool:
    if not filter_text:
        return False

    # Handle: ${created_by} = ?
    equal_match = re.search(
        r"\$\{created_by\}\s*=\s*(\d+)",
        filter_text,
        re.IGNORECASE,
    )

    if equal_match:
        return int(equal_match.group(1)) == user_id

    # Handle: ${created_by} in ()
    in_match = re.search(
        r"\$\{created_by\}\s+in\s*\(([^)]+)\)",
        filter_text,
        re.IGNORECASE,
    )

    if in_match:
        allowed_ids = [
            int(value.strip())
            for value in in_match.group(1).split(",")
            if value.strip().isdigit()
        ]

        return user_id in allowed_ids

    return False


def get_permitted_users_for_created_by(form, created_by_id):
    filters = FormDataFilter.objects.filter(
        form=form,
        filter_text__icontains="${created_by}",
    ).prefetch_related("permitted_users")

    permitted_users = User.objects.none()

    for data_filter in filters:
        if filter_has_created_by_value(data_filter.filter_text, created_by_id):
            permitted_users |= data_filter.permitted_users.all()

    return permitted_users.distinct()







    
    
