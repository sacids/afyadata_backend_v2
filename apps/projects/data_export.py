"""CSV rows for individual forms and linked submission hierarchies."""

from collections import defaultdict

from . import utils
from .dataset_import_service import csv_safe
from .models import FormData, FormDefinition


def export_rows(form, submissions, language=None, include_children=False):
    forms = [form]
    edges = defaultdict(list)
    if include_children:
        project_forms = list(FormDefinition.objects.filter(project_id=form.project_id).order_by("code", "pk"))
        by_code = defaultdict(list)
        for child in project_forms:
            by_code[child.code].append(child)
        seen = {form.pk}
        for parent in forms:
            codes = {int(code.strip()) for code in (parent.children or "").split(",") if code.strip().isdigit()}
            for code in sorted(codes):
                for child in by_code[code]:
                    edges[parent.pk].append(child.pk)
                    if child.pk not in seen:
                        seen.add(child.pk)
                        forms.append(child)

    headers = {}
    for current in forms:
        definition = utils.load_json(current.form_defn) or {}
        lang = language if language in definition.get("languages", []) else None
        headers[current.pk] = utils.get_table_header(definition, lang=lang) if definition.get("pages") else {}

    def values(current, record):
        if record is None:
            return [""] * (len(headers[current.pk]) + 2)
        data = record.form_data if isinstance(record.form_data, dict) else {}
        return [record.uuid, record.parent_id or ""] + [data.get(key, "") for key in headers[current.pk]]

    columns = []
    for current in forms:
        labels = ["UUID", "Parent UUID"] + [label or key for key, label in headers[current.pk].items()]
        prefix = f"{current.title} [{current.code}] / " if include_children else ""
        columns.extend(prefix + str(label) for label in labels)
    yield [csv_safe(value) for value in columns]

    linked = defaultdict(list)
    if include_children:
        descendants = FormData.objects.filter(form_id__in=[current.pk for current in forms], deleted=0).order_by("pk")
        for record in descendants.iterator():
            linked[(record.form_id, record.parent_id)].append(record)

    def paths(record, path):
        path = {**path, record.form_id: record}
        children = [child for child_form in edges[record.form_id] if child_form not in path for child in linked[(child_form, record.uuid)]]
        if not children:
            yield path
        else:
            for child in children:
                yield from paths(child, path)

    for record in submissions.iterator():
        for path in paths(record, {}) if include_children else [{form.pk: record}]:
            yield [csv_safe(value) if isinstance(value, str) else value for current in forms for value in values(current, path.get(current.pk))]
