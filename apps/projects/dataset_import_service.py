"""Bounded dataset parsing, preview and atomic imports without form validation."""

import csv
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import math
from pathlib import Path
import re
import zipfile
import uuid

from django.db import transaction
from django.db.models import Q
from django.db.models.fields.json import KeyTransform
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from .models import FormData, FormDataImportBatch, FormDefinition
from .web_form_calculations import CalculationError, evaluate_calculation
from .web_form_service import WebFormDefinitionService, related_child_forms


MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLUMNS = 200
IMPORT_POLICY = "unvalidated-v3"
SPECIAL_FIELDS = {"_uuid": "Submission UUID", "_source_id": "Source ID", "_match_key": "Matching value", "_parent_id": "Parent UUID or imported source ID"}
ALIASES = {"ncattle2": "count_cattle", "ncows2": "count_cow", "nbull2": "count_bull", "ngoat2": "count_goat", "nsheep2": "count_sheep", "parentuuid": "_parent_id"}


class DatasetImportError(ValueError):
    pass


def definition_hash(form):
    return hashlib.sha256((form.form_defn or "").encode()).hexdigest()


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DatasetImportError("Non-finite numbers are not supported.")
        if value.is_integer():
            return str(int(value))
    return str(value).strip()


def read_dataset(upload):
    if upload.size > MAX_BYTES:
        raise DatasetImportError("The file must be 5 MB or smaller.")
    content = upload.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise DatasetImportError("The file must be 5 MB or smaller.")
    extension = Path(upload.name).suffix.lower()
    try:
        if extension == ".csv":
            text = content.decode("utf-8-sig")
            try:
                dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            iterator = csv.reader(io.StringIO(text, newline=""), dialect)
            rows = bounded_rows(iterator)
        elif extension == ".xlsx":
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if sum(item.file_size for item in archive.infolist()) > 40 * 1024 * 1024:
                    raise DatasetImportError("The workbook expands beyond the allowed size.")
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=False, keep_links=False)
            try:
                sheet = book["Data"] if "Data" in book.sheetnames else book.worksheets[0]
                iterator = sheet.iter_rows()
                def values():
                    for row in iterator:
                        if any(cell.data_type == "f" for cell in row):
                            raise DatasetImportError("Replace Excel formulas with their values before uploading.")
                        yield [cell.value for cell in row]
                rows = bounded_rows(values())
            finally:
                book.close()
        else:
            raise DatasetImportError("Choose a UTF-8 CSV or .xlsx workbook.")
    except (UnicodeError, csv.Error, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        if isinstance(exc, DatasetImportError):
            raise
        raise DatasetImportError("The file could not be read. Use UTF-8 CSV or a valid .xlsx workbook.") from exc
    if len(rows) < 2:
        raise DatasetImportError("The file needs a header and at least one data row.")
    headers = rows[0]
    if any(not name for name in headers):
        raise DatasetImportError("Every column needs a header.")
    data = []
    for number, row in enumerate(rows[1:], 2):
        if not any(row):
            continue
        if len(row) > len(headers):
            raise DatasetImportError(f"Row {number} has more cells than the header.")
        data.append({"number": number, "values": row + [""] * (len(headers) - len(row))})
    if not data:
        raise DatasetImportError("The file contains no data rows.")
    return {"headers": headers, "rows": data}


def bounded_rows(iterator):
    rows = []
    for row in iterator:
        if len(row) > MAX_COLUMNS:
            raise DatasetImportError(f"Use at most {MAX_COLUMNS} columns.")
        rows.append([cell_text(value) for value in row])
        if len(rows) > MAX_ROWS + 1:
            raise DatasetImportError(f"Use at most {MAX_ROWS} data rows per upload.")
    return rows


def normalized_header(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def submission_uuid(value):
    value = cell_text(value)
    if not value:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise DatasetImportError("Submission UUID must be a valid UUID. Leave it blank to generate one automatically.") from exc


def csv_safe(value):
    value = cell_text(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


class FormDatasetImporter:
    def __init__(self, form, user):
        self.form = form
        self.user = user
        self.service = WebFormDefinitionService(form, user=user)
        self.all_fields = list(self.service.fields())
        self.fields = [f for f in self.all_fields if not f["is_note"] and f["type"] != "calculate" and not f["calculation"] and not f["is_file"]]
        self.by_name = {f["name"]: f for f in self.fields}
        if self.by_name.keys() & SPECIAL_FIELDS.keys():
            raise DatasetImportError("This form uses reserved import column names.")
        self.targets = [{"name": key, "label": value, "required": False, "type": "metadata"} for key, value in SPECIAL_FIELDS.items()] + self.fields
        self.match_fields = [{"name": "uuid", "label": "Submission UUID"}, {"name": "_source_id", "label": "Imported source ID"}] + [f for f in self.fields if not f["is_select_multiple"]]
        self.calculations = self.service.calculation_plan()
        self._source_index = None
        self._parent_index = None

    def header_matches(self, target, headers):
        aliases = {normalized_header(target["name"]), normalized_header(target["label"])}
        if target["name"] == "_source_id" and normalized_header(getattr(self.form, "title", "")) == "farm":
            aliases.add("farmid")
        if target["name"] == "_parent_id" and any(normalized_header(header).startswith("linkage") and normalized_header(header).endswith("uuid") for header in headers):
            if getattr(self.form, "pk", None) and getattr(self.form, "project_id", None):
                aliases.update("linkage" + normalized_header(title) + "uuid" for title in self.parent_forms().values())
        return [i for i, header in enumerate(headers) if normalized_header(header) in aliases or ALIASES.get(normalized_header(header)) == target["name"]]

    def suggest_mapping(self, headers):
        suggestions = {}
        for target in self.targets:
            matches = self.header_matches(target, headers)
            if len(matches) == 1:
                suggestions[target["name"]] = matches[0]
        return suggestions

    def template(self, kind):
        child = not self.form.is_root or self.form.form_role != FormDefinition.FormRole.ROOT
        columns = ["_uuid"] + (["_parent_id"] if child else []) + [field["name"] for field in self.fields]
        if kind == "csv":
            stream = io.StringIO(newline="")
            csv.writer(stream).writerow(columns)
            return b"\xef\xbb\xbf" + stream.getvalue().encode("utf-8")
        book = Workbook()
        book.properties.title = f"{self.form.title} - Dataset import template"
        book.properties.creator = "AfyaData"
        data = book.active
        data.title = "Data"
        data.append(columns)
        data.freeze_panes = "B2"
        data.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{MAX_ROWS + 1}"
        data.sheet_properties.tabColor = "15803D"
        for index, name in enumerate(columns, 1):
            letter = get_column_letter(index)
            field = self.by_name.get(name, {})
            numeric = field.get("type") in {"integer", "int", "decimal", "float"}
            number_format = "General" if numeric else "@"
            data.column_dimensions[letter].width = 38 if name.startswith("_") else min(40, max(20, len(name) + 3))
            data.column_dimensions[letter].number_format = number_format
            data.cell(row=2, column=index).number_format = number_format
        fields = book.create_sheet("Fields")
        fields.append(["Column", "Label", "Type", "Form required", "Entry guidance", "Hint", "Choice filter", "Relevance", "Constraint", "In Data sheet"])
        metadata_help = {
            "_uuid": "Optional. Keep an existing or generated UUID; leave blank to generate one on import.",
            "_parent_id": "Required for each child row. Use the UUID of an existing related parent, or a previously imported parent source ID.",
            "_source_id": "Advanced. Add this column to Data only when an external source identifier is needed.",
            "_match_key": "Advanced. Add this column to Data only when supplying a separate update matching value.",
        }
        guide_fields = [target for target in self.targets if target["type"] == "metadata"] + [field for field in self.all_fields if not field["is_note"]]
        for target in guide_fields:
            name = target["name"]
            if name in metadata_help:
                guidance = metadata_help[name]
                if name == "_parent_id" and not child:
                    guidance = "Not needed for this root form."
            elif target["type"] == "calculate" or target.get("calculation"):
                guidance = "Calculated during import where supported; do not enter a spreadsheet formula."
            elif target.get("is_file"):
                guidance = "Not imported from spreadsheet paths. Upload files through the web form."
            elif target.get("is_select_multiple"):
                guidance = 'Use codes separated by semicolons or a JSON array, for example ["code1", "code2"].'
            elif target.get("options"):
                guidance = "Use a code from Choices. The dropdown lists all choices, not a cascading subset."
            elif target["type"] in {"date", "datetime", "dateTime"}:
                guidance = "Use YYYY-MM-DD or select the matching source date format during import."
            else:
                guidance = "Enter the value for this field."
            fields.append([name, target["label"], target["type"], "Yes" if target["required"] else "No", guidance, target.get("hint", ""), target.get("choice_filter", ""), target.get("relevant", ""), target.get("constraint", ""), "Yes" if name in columns else "No"])
        choices = book.create_sheet("Choices")
        choices.append(["Field", "Code", "Label", "Filter attributes"])
        for index, field in enumerate(self.fields, 1):
            first_row = choices.max_row + 1
            for option in field["options"]:
                attributes = {k: v for k, v in option["attributes"].items() if v is not None and not k.startswith(("label", "hint")) and k not in {"list_name", "name"}}
                choices.append([field["name"], cell_text(option["value"]), option["label"], json.dumps(attributes, ensure_ascii=False)])
            if field["is_select_one"] and field["options"]:
                range_name = f"ImportChoices{index}"
                book.defined_names.add(DefinedName(range_name, attr_text=f"'Choices'!$B${first_row}:$B${choices.max_row}"))
                dropdown = DataValidation(type="list", formula1=f"={range_name}", allow_blank=True)
                dropdown.showErrorMessage = False
                dropdown.showInputMessage = True
                dropdown.promptTitle = "Choice codes"
                dropdown.prompt = "Choose a code. See Choices for labels and filter attributes. Other supplied values are allowed."
                data.add_data_validation(dropdown)
                letter = get_column_letter(columns.index(field["name"]) + 1)
                dropdown.add(f"{letter}2:{letter}{MAX_ROWS + 1}")
        notes = book.create_sheet("Import Notes")
        notes.append(["Topic", "Details"])
        for row in [
            ["Form", self.form.title],
            ["Template columns", "Keep row 1 as the column headers. Enter values from row 2. Do not insert title or instruction rows in Data."],
            ["Data", "Enter one submission per row. Upload the Data sheet."],
            ["Parent records", "Each child row needs its own parent UUID or imported parent source ID. A file can contain multiple parents." if child else "This is a root form; no parent column is needed."],
            ["Advanced columns", "Source ID (_source_id) and Matching value (_match_key) are omitted by default. Add these exact headers to Data if needed."],
            ["_uuid", "Optional supplied submission UUID. Blank cells generate a new UUID. Existing UUIDs are never changed by updates."],
            ["Choices", "Known codes/labels are converted where possible; other values are kept as supplied."],
            ["Form rules", "Required fields, constraints, relevance and choice filters do not block dataset imports."],
            ["Multiple selections", 'Use a JSON array of codes, for example ["cattle", "goat"], or semicolon-separated values.'],
            ["Dates", "Use YYYY-MM-DD, or choose the source date format during upload."],
            ["_source_id", "Optional external identifier retained in the import audit for future matching and parent links."],
            ["Identifiers", "Keep names, phone numbers and identifiers as Text to preserve leading zeros. Paste generated UUID formulas as values before uploading."],
            ["_match_key", "Value of the selected matching field for updates. May use the mapped field or _source_id when applicable."],
            ["_parent_id", "Parent submission UUID or a source ID from an earlier import of a related parent form."],
            ["Calculated fields", "Calculated where possible. Calculation failures are notices, not import blockers."],
            ["Uploads", "File/image uploads are not imported from spreadsheet paths. Existing files are retained on updates."],
            ["Limits", f"Up to {MAX_ROWS:,} rows, {MAX_COLUMNS} columns and 5 MB. No sample submissions are included."],
        ]:
            notes.append(row)
        border_side = Side(style="thin", color="CBD5E1")
        cell_border = Border(left=border_side, right=border_side, top=border_side, bottom=border_side)
        for sheet in book:
            sheet.sheet_view.showGridLines = False
            sheet.freeze_panes = "B2" if sheet is data else "A2"
            sheet.row_dimensions[1].height = 30
            sheet.print_title_rows = "1:1"
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
            sheet.page_setup.orientation = "landscape"
            sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
            sheet.page_setup.fitToWidth = 1
            sheet.page_setup.fitToHeight = 0
            if sheet is not data:
                sheet.auto_filter.ref = sheet.dimensions
                sheet.sheet_properties.tabColor = "64748B"
                for column in sheet.columns:
                    sheet.column_dimensions[column[0].column_letter].width = min(70, max(18, max(len(str(cell.value or "")) for cell in column) + 2))
            for row in sheet:
                for cell in row:
                    cell.font = Font(name="Calibri", size=11)
                    cell.border = cell_border
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
                    if cell.row == 1:
                        color = "0F766E" if sheet is data and cell.value in SPECIAL_FIELDS else "166534" if sheet is data else "475569"
                        cell.fill = PatternFill("solid", fgColor=color)
                        cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
                    elif sheet is not data:
                        cell.fill = PatternFill("solid", fgColor="F1F5F9" if cell.row % 2 == 0 else "FFFFFF")
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
            if sheet is not data:
                for row_index in range(2, sheet.max_row + 1):
                    lines = max(
                        sum(max(1, math.ceil(len(line) / max(10, int(sheet.column_dimensions[cell.column_letter].width) - 2))) for line in str(cell.value or "").split("\n"))
                        for cell in sheet[row_index]
                    )
                    sheet.row_dimensions[row_index].height = min(409, max(30, lines * 14 + 10))
        output = io.BytesIO()
        book.save(output)
        book.close()
        return output.getvalue()

    def configuration(self, post, width):
        mode = post.get("mode", "create")
        match_field = post.get("match_field", "uuid")
        if mode not in {"create", "update", "upsert"} or match_field not in {f["name"] for f in self.match_fields}:
            raise DatasetImportError("Choose a valid import mode and matching field.")
        date_format = post.get("date_format", "%Y-%m-%d")
        if date_format not in {"%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"}:
            raise DatasetImportError("Choose a valid date format.")
        mapping = {}
        for target in self.targets:
            index = post.get("map_" + target["name"], "")
            if index != "":
                try:
                    index = int(index)
                except (TypeError, ValueError) as exc:
                    raise DatasetImportError("Invalid column mapping.") from exc
                if not 0 <= index < width:
                    raise DatasetImportError("Invalid column mapping.")
                mapping[target["name"]] = index
        if not any(key in self.by_name for key in mapping):
            raise DatasetImportError("Map at least one form field.")
        match_target = {"uuid": "_uuid", "_source_id": "_source_id"}.get(match_field, match_field)
        if mode != "create" and "_match_key" not in mapping and match_target not in mapping:
            raise DatasetImportError("Map the matching value or the selected matching field.")
        return {"mode": mode, "match_field": match_field, "date_format": date_format, "missing_na": post.get("missing_na") == "on", "mapping": mapping, "import_policy": IMPORT_POLICY}

    def source_index(self):
        if self._source_index is None:
            self._source_index = {}
            batches = FormDataImportBatch.objects.filter(form__project_id=self.form.project_id, status="imported").only("form_id", "source_records")
            for batch in batches:
                for source_id, record_uuid in batch.source_records.items():
                    self._source_index.setdefault((str(batch.form_id), source_id), set()).add(record_uuid)
        return self._source_index

    def parent_forms(self):
        if self._parent_index is None:
            parents = [f for f in FormDefinition.objects.filter(project_id=self.form.project_id, active=1) if related_child_forms(f).filter(pk=self.form.pk).exists()]
            self._parent_index = {str(f.pk): f.title for f in parents}
        return self._parent_index

    def parent(self, value):
        if not value:
            return None
        self.parent_forms()
        uuids = {value}
        for form_id in self._parent_index:
            uuids.update(self.source_index().get((form_id, value), set()))
        lookup = Q(uuid__in=uuids)
        try:
            normalized = submission_uuid(value)
        except DatasetImportError:
            normalized = None
        if normalized:
            lookup |= Q(uuid__iexact=normalized)
        matches = list(FormData.objects.select_related("form").filter(lookup, form_id__in=self._parent_index, deleted=0)[:2])
        if len(matches) != 1:
            raise DatasetImportError("Parent not found or ambiguous; use a UUID from a related parent form.")
        return matches[0]

    def match(self, key, configuration, parent_instance=None):
        if configuration["mode"] == "create":
            return None
        if not key:
            raise DatasetImportError("A matching value is required for this row.")
        field = configuration["match_field"]
        matches = FormData.objects.select_related("form").filter(form=self.form, deleted=0)
        if parent_instance:
            matches = matches.filter(parent_id=parent_instance.uuid)
        if field == "uuid":
            try:
                key = submission_uuid(key) or key
            except DatasetImportError:
                pass
            matches = matches.filter(uuid__iexact=key)
        elif field == "_source_id":
            matches = matches.filter(uuid__in=self.source_index().get((str(self.form.pk), key), set()))
        else:
            value, _ = self.import_scalar(self.by_name[field], key, configuration)
            if value == "":
                raise DatasetImportError("A nonempty matching value is required for this row.")
            matches = matches.annotate(import_matching_value=KeyTransform(field, "form_data")).filter(import_matching_value=value)
        records = list(matches[:2])
        if len(records) > 1:
            raise DatasetImportError("More than one existing submission matches this row.")
        if not records and configuration["mode"] == "update":
            raise DatasetImportError("No existing submission matches this row.")
        return records[0] if records else None

    def scalar(self, field, value, configuration):
        value = cell_text(value)
        if configuration["missing_na"] and value.upper() in {"NA", "N/A", "NULL"} and field["type"] in {"integer", "int", "decimal", "float", "date", "datetime", "dateTime"}:
            return ""
        if not value:
            return ""
        if field["type"] in {"integer", "int", "decimal", "float"}:
            try:
                number = Decimal(value)
                if not number.is_finite() or (field["type"] in {"integer", "int"} and number != number.to_integral_value()):
                    raise InvalidOperation
                if field["type"] in {"decimal", "float"} and not math.isfinite(float(number)):
                    raise InvalidOperation
                return str(int(number)) if field["type"] in {"integer", "int"} else str(number)
            except (InvalidOperation, ValueError, OverflowError) as exc:
                raise DatasetImportError("Enter a valid finite number; integer fields require whole numbers.") from exc
        if field["type"] == "date":
            try:
                try:
                    return date.fromisoformat(value[:10] if re.match(r"^\d{4}-\d\d-\d\dT", value) else value).isoformat()
                except ValueError:
                    return datetime.strptime(value, configuration["date_format"]).date().isoformat()
            except ValueError as exc:
                raise DatasetImportError("Enter a valid date in the selected source format.") from exc
        if field["type"] in {"datetime", "dateTime"}:
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
            except ValueError as exc:
                raise DatasetImportError("Enter an ISO date and time.") from exc
        if field["type"] == "geopoint":
            try:
                parts = [float(part) for part in value.split()]
                if len(parts) not in {2, 4} or not all(math.isfinite(part) for part in parts) or not -90 <= parts[0] <= 90 or not -180 <= parts[1] <= 180 or (len(parts) == 4 and parts[3] < 0):
                    raise ValueError
            except ValueError as exc:
                raise DatasetImportError("Use latitude longitude, optionally followed by altitude and accuracy.") from exc
        return value

    def normalize_choices(self, field, value, data):
        allowed = self.service._option_values(field, data)
        options = [o for o in field["options"] if str(o["value"]) in allowed]
        def resolve(item):
            item = cell_text(item)
            if item in allowed:
                return item
            matches = {str(o["value"]) for o in options if item.casefold() in {cell_text(label).casefold() for key, label in o["attributes"].items() if key == "label" or key.startswith("label::")} or item.casefold() == o["label"].casefold()}
            if len(matches) != 1:
                raise DatasetImportError("Choose an allowed option code or unambiguous label for the selected parent.")
            return matches.pop()
        if value in ("", None, []):
            return [] if field["is_select_multiple"] else ""
        if not field["is_select_multiple"]:
            return resolve(value)
        if not isinstance(value, list):
            value = cell_text(value)
            if value.startswith("["):
                try:
                    value = json.loads(value)
                except ValueError as exc:
                    raise DatasetImportError("Use a JSON array or semicolon-separated choices.") from exc
                if not isinstance(value, list):
                    raise DatasetImportError("Use a list of selected choices.")
            else:
                try:
                    value = [resolve(value)]
                except DatasetImportError:
                    value = re.split(r"\s*[;|,]\s*", value) if re.search(r"[;|,]", value) else value.split()
        return list(dict.fromkeys(resolve(item) for item in value))

    def import_scalar(self, field, value, configuration):
        try:
            converted = self.scalar(field, value, configuration)
            if converted != "" and field["type"] in {"integer", "int"}:
                converted = int(converted)
            elif converted != "" and field["type"] in {"decimal", "float"}:
                converted = float(converted)
            return converted, ""
        except DatasetImportError:
            return cell_text(value), "Kept as supplied; could not convert to the form field type."

    def normalized_payload(self, mapped, existing, configuration):
        values = dict(existing.form_data or {}) if existing else {}
        incoming = {name: value for name, value in mapped.items() if name in self.by_name}
        values.update(incoming)
        notices = {}
        calculations = {item["name"]: item for item in self.calculations}
        pending = {f["name"]: f for f in self.all_fields if f["name"] in incoming or f["name"] in calculations}
        while pending:
            ready = [name for name, field in pending.items() if not ((set(re.findall(r"\$\{([^}]+)\}", field["choice_filter"] + " " + field["calculation"])) - {name}) & pending.keys())]
            if not ready:
                ready = list(pending)
            for name in ready:
                field = pending.pop(name)
                if name in calculations:
                    item = calculations[name]
                    try:
                        if item["error"]:
                            raise CalculationError(item["error"])
                        result = evaluate_calculation(item["tree"], values)
                        if isinstance(result, float):
                            if not math.isfinite(result):
                                raise CalculationError("Calculation did not produce a finite value.")
                            if result.is_integer():
                                result = int(result)
                        values[name] = result
                    except CalculationError:
                        notices[name] = "Could not calculate this field; any existing value is retained."
                elif field["is_select_one"] or field["is_select_multiple"]:
                    try:
                        values[name] = self.normalize_choices(field, incoming[name], values)
                    except (DatasetImportError, CalculationError):
                        unfiltered = {**field, "choice_filter_tree": None, "choice_filter_error": ""}
                        try:
                            values[name] = self.normalize_choices(unfiltered, incoming[name], values)
                        except (DatasetImportError, CalculationError):
                            values[name] = incoming[name]
                        notices[name] = "Choice rules were not enforced; the value was kept or converted to a known code."
                else:
                    values[name], notice = self.import_scalar(field, incoming[name], configuration)
                    if notice:
                        notices[name] = notice
        return values, notices

    def save_submission(self, item):
        now = timezone.now()
        values = {
            "title": self.service._submission_title(item["data"], now),
            "form_data": item["data"], "updated_at": now, "last_updated_at": now,
            "updated_by": self.user, "last_updated_by": self.user, "synced": 0,
        }
        if item["parent"]:
            values["parent_id"] = item["parent"].uuid
        if item["existing"]:
            instance = item["existing"]
            FormData.objects.filter(pk=instance.pk).update(**values)
            for name, value in values.items():
                setattr(instance, name, value)
            return instance
        instance_uuid = item.get("uuid") or str(uuid.uuid4())
        return FormData.objects.create(
            **values, uuid=instance_uuid, original_uuid=instance_uuid, form=self.form,
            created_at=now, created_by=self.user, created_by_name=self.service._created_by_name(), deleted=0,
        )

    def review(self, dataset, configuration):
        prepared, errors, seen, seen_sources, seen_uuids = [], [], set(), set(), set()
        mapping = dict(configuration["mapping"])
        if configuration.get("parent_id") and "_parent_id" not in mapping:
            matches = self.header_matches({"name": "_parent_id", "label": SPECIAL_FIELDS["_parent_id"]}, dataset["headers"])
            if len(matches) > 1:
                raise DatasetImportError("Ambiguous parent columns. Map the Parent UUID field to the correct column.")
            if matches:
                mapping["_parent_id"] = matches[0]
        row_parents = "_parent_id" in mapping
        bound_parent = self.parent(configuration["parent_id"]) if configuration.get("parent_id") and not row_parents else None
        for row in dataset["rows"]:
            mapped = {name: row["values"][index] for name, index in mapping.items()}
            try:
                if row_parents and not mapped.get("_parent_id"):
                    raise DatasetImportError("A parent UUID or imported parent source ID is required for every row in the parent column.")
                parent = self.parent(mapped["_parent_id"]) if row_parents else bound_parent
                supplied_uuid = submission_uuid(mapped.get("_uuid", ""))
                if supplied_uuid:
                    if supplied_uuid in seen_uuids:
                        raise DatasetImportError("Duplicate submission UUID in this file.")
                    seen_uuids.add(supplied_uuid)
                match_target = {"uuid": "_uuid", "_source_id": "_source_id"}.get(configuration["match_field"], configuration["match_field"])
                key = mapped.get("_match_key") or mapped.get(match_target, "")
                existing = self.match(key, configuration, parent_instance=parent)
                if supplied_uuid:
                    if existing:
                        try:
                            existing_uuid = submission_uuid(existing.uuid)
                        except DatasetImportError:
                            existing_uuid = existing.uuid
                        if supplied_uuid != existing_uuid:
                            raise DatasetImportError("The supplied UUID differs from the matched submission. Existing UUIDs cannot be changed.")
                    collisions = FormData.objects.filter(uuid__iexact=supplied_uuid)
                    if existing:
                        collisions = collisions.exclude(pk=existing.pk)
                    if collisions.exists():
                        raise DatasetImportError("This submission UUID already exists, including deleted records. Update the matching active record or supply a new UUID.")
                    if configuration["mode"] != "create" and configuration["match_field"] == "uuid" and key and submission_uuid(key) != supplied_uuid:
                        raise DatasetImportError("The matching UUID and supplied submission UUID must be the same.")
                if configuration["mode"] != "create" and configuration["match_field"] in self.by_name and configuration["match_field"] not in mapped:
                    mapped[configuration["match_field"]] = key
                source_id = mapped.get("_source_id", "")
                if source_id and source_id in seen_sources:
                    raise DatasetImportError("Duplicate source identifier in this file.")
                if source_id:
                    seen_sources.add(source_id)
                identity_key = self.import_scalar(self.by_name[configuration["match_field"]], key, configuration)[0] if configuration["match_field"] in self.by_name else key
                identity = ("record", existing.uuid) if existing else ("key", parent.uuid if parent else None, identity_key) if configuration["mode"] != "create" else ("source", source_id) if source_id else ("row", row["number"])
                if identity in seen:
                    raise DatasetImportError("Duplicate matching/source identifier in this file.")
                seen.add(identity)
                if source_id:
                    previous = self.source_index().get((str(self.form.pk), source_id), set())
                    if previous and (not existing or previous != {existing.uuid}):
                        raise DatasetImportError("This source ID already belongs to a different imported submission.")
                if not parent and existing and existing.parent_id:
                    parent = self.parent(existing.parent_id)
                if not parent and not existing and (not self.form.is_root or self.form.form_role != FormDefinition.FormRole.ROOT):
                    raise DatasetImportError("A parent UUID or imported parent source ID is required.")
                data, notices = self.normalized_payload(mapped, existing, configuration)
                prepared.append({"row": row["number"], "existing": existing, "parent": parent, "source_id": source_id, "uuid": supplied_uuid, "data": data, "notices": notices})
            except DatasetImportError as exc:
                errors.append({"row": row["number"], "field": "", "message": str(exc)})
        return prepared, errors

    def commit(self, batch_id, confirmation_token):
        with transaction.atomic():
            batch = FormDataImportBatch.objects.select_for_update().get(pk=batch_id, user=self.user, form=self.form)
            FormDefinition.objects.select_for_update().get(pk=self.form.pk)
            self.form.refresh_from_db()
            if batch.status == "imported":
                return batch
            if not confirmation_token or batch.configuration.get("confirmation_token") != confirmation_token:
                raise DatasetImportError("The preview changed. Preview the mapping again before confirming.")
            if not self.form.active:
                raise DatasetImportError("This form is no longer active.")
            if batch.status != "previewed" or batch.configuration.get("import_policy") != IMPORT_POLICY or batch.created_at < timezone.now() - timedelta(hours=24):
                raise DatasetImportError("Preview this upload again before importing.")
            if batch.definition_hash != definition_hash(self.form):
                raise DatasetImportError("The form definition changed. Upload and preview a fresh file.")
            self._source_index = None
            self._parent_index = None
            if batch.configuration.get("parent_id"):
                parent = self.parent(batch.configuration["parent_id"])
                FormData.objects.select_for_update().get(pk=parent.pk)
            prepared, errors = self.review(batch.dataset, batch.configuration)
            if errors:
                raise DatasetImportError(f"The data changed since preview. Row {errors[0]['row']}: {errors[0]['message']}")
            created = updated = 0
            output = {}
            for item in prepared:
                existing = item["existing"]
                if existing:
                    snapshot_time = existing.updated_at
                    existing = FormData.objects.select_for_update().filter(pk=existing.pk, form=self.form, deleted=0).first()
                    if not existing or existing.updated_at != snapshot_time:
                        raise DatasetImportError("A matching submission changed during confirmation. Preview again.")
                    item["existing"] = existing
                    updated += 1
                else:
                    created += 1
                instance = self.save_submission(item)
                if item["source_id"]:
                    output[item["source_id"]] = instance.uuid
            batch.status = "imported"
            batch.created_count, batch.updated_count = created, updated
            batch.source_records = output
            batch.dataset = {}
            batch.completed_at = timezone.now()
            batch.save()
            return batch
