"""Bounded dataset parsing, mapping, validation and atomic form-data imports."""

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

from django.db import transaction
from django.db.models.fields.json import KeyTransform
from django.http import QueryDict
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from .models import FormData, FormDataImportBatch, FormDefinition
from .web_form_calculations import CalculationError, calculation_value
from .web_form_service import WebFormDefinitionService, related_child_forms


MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLUMNS = 200
SPECIAL_FIELDS = {"_source_id": "Source ID", "_match_key": "Matching value", "_parent_id": "Parent UUID or imported source ID"}
ALIASES = {"ncattle2": "count_cattle", "ncows2": "count_cow", "nbull2": "count_bull", "ngoat2": "count_goat", "nsheep2": "count_sheep"}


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

    def suggest_mapping(self, headers):
        suggestions = {}
        for target in self.targets:
            aliases = {normalized_header(target["name"]), normalized_header(target["label"])}
            matches = [i for i, header in enumerate(headers) if normalized_header(header) in aliases or ALIASES.get(normalized_header(header)) == target["name"]]
            if len(matches) == 1:
                suggestions[target["name"]] = matches[0]
        return suggestions

    def template(self, kind):
        columns = list(SPECIAL_FIELDS) + [field["name"] for field in self.fields]
        if kind == "csv":
            stream = io.StringIO(newline="")
            csv.writer(stream).writerow(columns)
            return b"\xef\xbb\xbf" + stream.getvalue().encode("utf-8")
        book = Workbook()
        data = book.active
        data.title = "Data"
        data.append(columns)
        data.freeze_panes = "A2"
        for cell in data[1]:
            cell.font = Font(bold=True)
        for column in data.columns:
            data.column_dimensions[column[0].column_letter].width = 24
            data.column_dimensions[column[0].column_letter].number_format = "@"
            data.cell(row=2, column=column[0].column).number_format = "@"
        fields = book.create_sheet("Fields")
        fields.append(["Column", "Label", "Type", "Required", "Choice filter"])
        for target in self.targets:
            fields.append([target["name"], target["label"], target["type"], "Yes" if target["required"] else "No", target.get("choice_filter", "")])
        choices = book.create_sheet("Choices")
        choices.append(["Field", "Code", "Label", "Filter attributes"])
        for field in self.fields:
            for option in field["options"]:
                attributes = {k: v for k, v in option["attributes"].items() if v is not None and not k.startswith(("label", "hint")) and k not in {"list_name", "name"}}
                choices.append([field["name"], cell_text(option["value"]), option["label"], json.dumps(attributes, ensure_ascii=False)])
        notes = book.create_sheet("Import Notes")
        for row in [
            ["Data", "Enter one submission per row. Upload the Data sheet."],
            ["Choices", "Use option codes or unambiguous labels. Parent-dependent choices must match their parent."],
            ["Multiple selections", 'Use a JSON array of codes, for example ["cattle", "goat"], or semicolon-separated values.'],
            ["Dates", "Use YYYY-MM-DD, or choose the source date format during upload."],
            ["_source_id", "Optional external identifier retained in the import audit for future matching and parent links."],
            ["_match_key", "Value of the selected matching field for updates. May use the mapped field or _source_id when applicable."],
            ["_parent_id", "Parent submission UUID or a source ID from an earlier import of a related parent form."],
            ["Calculated fields", "Calculated automatically. Do not add them as editable columns."],
            ["Uploads", "File/image uploads are not imported from spreadsheet paths. Existing files are retained on updates."],
        ]:
            notes.append(row)
        for sheet in book:
            for row in sheet:
                for cell in row:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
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
        if mode != "create" and "_match_key" not in mapping and ("_source_id" if match_field == "_source_id" else match_field) not in mapping:
            raise DatasetImportError("Map the matching value or the selected matching field.")
        return {"mode": mode, "match_field": match_field, "date_format": date_format, "missing_na": post.get("missing_na") == "on", "mapping": mapping}

    def source_index(self):
        if self._source_index is None:
            self._source_index = {}
            batches = FormDataImportBatch.objects.filter(form__project_id=self.form.project_id, status="imported").only("form_id", "source_records")
            for batch in batches:
                for source_id, record_uuid in batch.source_records.items():
                    self._source_index.setdefault((str(batch.form_id), source_id), set()).add(record_uuid)
        return self._source_index

    def parent(self, value):
        if not value:
            return None
        if self._parent_index is None:
            parents = [f for f in FormDefinition.objects.filter(project_id=self.form.project_id, active=1) if related_child_forms(f).filter(pk=self.form.pk).exists()]
            self._parent_index = {str(f.pk) for f in parents}
        uuids = {value}
        for form_id in self._parent_index:
            uuids.update(self.source_index().get((form_id, value), set()))
        matches = list(FormData.objects.select_related("form").filter(form_id__in=self._parent_index, uuid__in=uuids, deleted=0)[:2])
        if len(matches) != 1:
            raise DatasetImportError("Parent not found or ambiguous; use a UUID from a related parent form.")
        return matches[0]

    def match(self, key, configuration):
        if configuration["mode"] == "create":
            return None
        if not key:
            raise DatasetImportError("A matching value is required for this row.")
        field = configuration["match_field"]
        matches = FormData.objects.select_related("form").filter(form=self.form, deleted=0)
        if field == "uuid":
            matches = matches.filter(uuid=key)
        elif field == "_source_id":
            matches = matches.filter(uuid__in=self.source_index().get((str(self.form.pk), key), set()))
        else:
            value = self.scalar(self.by_name[field], key, configuration)
            if value != "" and self.by_name[field]["type"] in {"integer", "int"}:
                value = int(value)
            elif value != "" and self.by_name[field]["type"] in {"decimal", "float"}:
                value = float(value)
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

    def normalized_payload(self, mapped, existing, configuration):
        values = dict(existing.form_data or {}) if existing else {}
        values.update({name: value for name, value in mapped.items() if name in self.by_name})
        errors = {}
        pending = {f["name"]: f for f in self.all_fields if not f["is_note"]}
        while pending:
            ready = [name for name, field in pending.items() if not ((set(re.findall(r"\$\{([^}]+)\}", field["choice_filter"] + " " + field["calculation"] + " " + field["relevant"])) - {name}) & pending.keys())]
            if not ready:
                raise DatasetImportError("The form contains circular choice or calculation dependencies.")
            for name in ready:
                field = pending.pop(name)
                try:
                    data = self.service._active_calculation_values(values, self.all_fields)
                    if field["calculation"] or field["type"] == "calculate":
                        item = next(item for item in self.calculations if item["name"] == name)
                        if item["error"]:
                            raise DatasetImportError(item["error"])
                        values[name] = calculation_value(item["tree"], data) if self.service._evaluate_relevant(field["relevant"], data) else ""
                    elif not field["is_file"]:
                        value = values.get(name, field["default"])
                        if not self.service._evaluate_relevant(field["relevant"], data):
                            values[name] = ""
                        elif field["is_select_one"] or field["is_select_multiple"]:
                            values[name] = self.normalize_choices(field, value, data)
                        else:
                            values[name] = self.scalar(field, value, configuration)
                except (DatasetImportError, CalculationError) as exc:
                    errors[name] = str(exc)
        post = QueryDict("", mutable=True)
        for name, value in values.items():
            if name in {field["name"] for field in self.all_fields}:
                post.setlist(name, [cell_text(item) for item in value] if isinstance(value, list) else [cell_text(value)])
        cleaned, _, validation_errors = self.service._clean_submission_payload(post, {}, existing_data=existing.form_data if existing else None)
        return post, cleaned, {**validation_errors, **errors}

    def review(self, dataset, configuration):
        prepared, errors, seen, seen_sources = [], [], set(), set()
        for row in dataset["rows"]:
            mapped = {name: row["values"][index] for name, index in configuration["mapping"].items()}
            try:
                key = mapped.get("_match_key") or mapped.get("_source_id" if configuration["match_field"] == "_source_id" else configuration["match_field"], "")
                existing = self.match(key, configuration)
                if configuration["mode"] != "create" and configuration["match_field"] in self.by_name and configuration["match_field"] not in mapped:
                    mapped[configuration["match_field"]] = key
                source_id = mapped.get("_source_id", "")
                if source_id and source_id in seen_sources:
                    raise DatasetImportError("Duplicate source identifier in this file.")
                if source_id:
                    seen_sources.add(source_id)
                identity = ("record", existing.uuid) if existing else ("key", key) if configuration["mode"] != "create" else ("source", source_id) if source_id else ("row", row["number"])
                if identity in seen:
                    raise DatasetImportError("Duplicate matching/source identifier in this file.")
                seen.add(identity)
                if source_id:
                    previous = self.source_index().get((str(self.form.pk), source_id), set())
                    if previous and (not existing or previous != {existing.uuid}):
                        raise DatasetImportError("This source ID already belongs to a different imported submission.")
                parent_value = mapped.get("_parent_id", "")
                parent = self.parent(parent_value) if parent_value else self.parent(existing.parent_id) if existing and existing.parent_id else None
                if not parent and not existing and self.form.form_role != FormDefinition.FormRole.ROOT:
                    raise DatasetImportError("A parent UUID or imported parent source ID is required.")
                post, cleaned, row_errors = self.normalized_payload(mapped, existing, configuration)
                if row_errors:
                    errors.extend({"row": row["number"], "field": name, "message": message} for name, message in row_errors.items())
                else:
                    prepared.append({"row": row["number"], "existing": existing, "parent": parent, "source_id": source_id, "post": post, "data": cleaned})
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
                raise DatasetImportError("The preview changed. Validate the mapping again before confirming.")
            if not self.form.active:
                raise DatasetImportError("This form is no longer active.")
            if batch.status != "validated" or batch.created_at < timezone.now() - timedelta(hours=24):
                raise DatasetImportError("Validate this upload again before importing.")
            if batch.definition_hash != definition_hash(self.form):
                raise DatasetImportError("The form definition changed. Upload and validate a fresh file.")
            self._source_index = None
            prepared, errors = self.review(batch.dataset, batch.configuration)
            if errors:
                raise DatasetImportError(f"The data changed since preview. Row {errors[0]['row']}: {errors[0]['message']}")
            created = updated = 0
            output = {}
            known_fields = {field["name"] for field in self.all_fields}
            for item in prepared:
                existing = item["existing"]
                if existing:
                    snapshot_time = existing.updated_at
                    existing = FormData.objects.select_for_update().filter(pk=existing.pk, form=self.form, deleted=0).first()
                    if not existing or existing.updated_at != snapshot_time:
                        raise DatasetImportError("A matching submission changed during confirmation. Validate again.")
                    extra = {key: value for key, value in existing.form_data.items() if key not in known_fields}
                    instance, errors = self.service.validate_and_update(existing, item["post"], {})
                    if not errors:
                        values = {"form_data": {**extra, **instance.form_data}}
                        if item["parent"]:
                            values["parent_id"] = item["parent"].uuid
                        FormData.objects.filter(pk=instance.pk).update(**values)
                    updated += 1
                else:
                    instance, errors = self.service.validate_and_save(item["post"], {}, parent_instance=item["parent"])
                    created += 1
                if errors:
                    raise DatasetImportError(f"Row {item['row']} failed validation; no rows were imported.")
                if item["source_id"]:
                    output[item["source_id"]] = instance.uuid
            batch.status = "imported"
            batch.created_count, batch.updated_count = created, updated
            batch.source_records = output
            batch.dataset = {}
            batch.completed_at = timezone.now()
            batch.save()
            return batch
