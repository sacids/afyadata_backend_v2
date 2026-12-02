"""Per-form prevalence settings and XLSForm definition previews."""

import copy
import json
from pathlib import Path
import tempfile
import zipfile

from django import forms

from . import x2jform
from .location_summary import location_fields, parse_result_mapping, result_fields
from .web_form_service import WebFormDefinitionService


def parse_survey_upload(upload, title):
    suffix = Path(upload.name).suffix.lower()
    if suffix not in {".xlsx", ".xls"} or upload.size > 10 * 1024 * 1024:
        raise ValueError("Upload an XLSForm (.xlsx or .xls) of 10 MB or less.")
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix) as temporary:
            for chunk in upload.chunks():
                temporary.write(chunk)
            temporary.flush()
            if suffix == ".xlsx":
                with zipfile.ZipFile(temporary.name) as archive:
                    if sum(item.file_size for item in archive.infolist()) > 40 * 1024 * 1024:
                        raise ValueError("The workbook expands beyond the allowed size.")
            definition = x2jform.x2jform(temporary.name, title)
            if not isinstance(definition, dict) or not definition.get("meta", {}).get("form_id"):
                raise ValueError("The XLSForm must define a form ID.")
            return definition
    finally:
        upload.seek(0)


def prevalence_field_options(form):
    units = [{"name": field["name"], "label": field["label"]} for field in WebFormDefinitionService(form).fields()
             if field["type"] in {"text", "string", "integer", "int", "barcode"} and not field["is_note"] and not field["is_file"]]
    return {"locations": [{"name": field["name"], "label": field["label"]} for field in location_fields(form)], "results": result_fields(form), "units": units}


def saved_prevalence_mapping(form):
    config = form.prevalence_config
    if not form.enable_prevalence:
        raise ValueError("Prevalence analysis is not enabled for this form.")
    if not isinstance(config, dict) or any(not isinstance(config.get(key, ""), str) for key in ("location_field", "result_field", "positive", "negative", "doubtful", "unit_field")):
        raise ValueError("The saved prevalence settings are invalid. Update this form's prevalence settings.")
    options = prevalence_field_options(form)
    if config.get("location_field") not in {field["name"] for field in options["locations"]}:
        raise ValueError("The saved location field is no longer available. Update this form's prevalence settings.")
    unit_field = config.get("unit_field", "")
    if unit_field and (unit_field not in {field["name"] for field in options["units"]} or unit_field in {config.get("location_field"), config.get("result_field")}):
        raise ValueError("The saved animal/sample ID field is invalid. Update this form's prevalence settings.")
    return {**parse_result_mapping(config, options["results"]), "unit_field": unit_field}


class PrevalenceSettingsMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.parsed_definition = None
        self.prevalence_options = prevalence_field_options(self.instance)
        config = self.instance.prevalence_config if isinstance(self.instance.prevalence_config, dict) else {}
        config = {key: value for key, value in config.items() if isinstance(value, str)}
        labels = {"location_field": "District/region field", "result_field": "Test-result field", "positive": "Positive value", "negative": "Negative value", "doubtful": "Doubtful value (optional)", "unit_field": "Animal/sample ID field (optional)"}
        for key, label in labels.items():
            choices = [("", "Not selected")]
            source = {"location_field": "locations", "result_field": "results", "unit_field": "units"}.get(key)
            if source:
                choices += [(field["name"], field["label"]) for field in self.prevalence_options[source]]
            self.fields["prevalence_" + key] = forms.CharField(required=False, max_length=200, label=label, widget=forms.Select(choices=choices) if source else forms.TextInput())
            if not self.is_bound:
                self.initial["prevalence_" + key] = config.get(key, "")
        self.fields["enable_prevalence"].widget.attrs.update({"x-model": "enabled"})
        self.prevalence_initial = {key: self["prevalence_" + key].value() or "" for key in labels}
        self.prevalence_initial["enabled"] = self["enable_prevalence"].value() in (True, "True", "true", "on", "1")

    def clean(self):
        cleaned = super().clean()
        upload = self.files.get("xlsform")
        candidate = copy.copy(self.instance)
        if upload:
            try:
                self.parsed_definition = parse_survey_upload(upload, cleaned.get("title", ""))
                candidate.form_defn = json.dumps(self.parsed_definition)
            except Exception as exc:
                self.add_error("xlsform", f"The XLSForm could not be read: {exc}")
                return cleaned
        if not cleaned.get("enable_prevalence"):
            self.instance.prevalence_config = {}
            return cleaned
        options = prevalence_field_options(candidate)
        config = {key: cleaned.get("prevalence_" + key, "").strip() for key in ("location_field", "result_field", "positive", "negative", "doubtful", "unit_field")}
        if config["location_field"] not in {field["name"] for field in options["locations"]}:
            self.add_error("prevalence_location_field", "Select a district or region field from this XLSForm.")
        if config["unit_field"] and config["unit_field"] not in {field["name"] for field in options["units"]}:
            self.add_error("prevalence_unit_field", "Select an animal/sample ID field from this XLSForm.")
        if config["unit_field"] in {config["location_field"], config["result_field"]} and config["unit_field"]:
            self.add_error("prevalence_unit_field", "The ID field must differ from the location and result fields.")
        try:
            parse_result_mapping(config, options["results"])
        except ValueError as exc:
            self.add_error("prevalence_result_field", str(exc))
        self.instance.prevalence_config = config
        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=False)
        if self.parsed_definition is not None:
            instance.form_defn = json.dumps(self.parsed_definition)
            instance.form_id = self.parsed_definition["meta"]["form_id"]
        elif "title" in self.changed_data and instance.form_defn:
            definition = json.loads(instance.form_defn)
            definition.setdefault("meta", {})["title"] = instance.title
            instance.form_defn = json.dumps(definition)
        if commit:
            instance.save()
            self.save_m2m()
        return instance
