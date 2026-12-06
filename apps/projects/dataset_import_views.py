"""Dataset upload, mapping, preview and confirmation views."""

import csv
from datetime import timedelta
import io
from pathlib import Path
import uuid
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views import View

from .dataset_import_service import MAX_BYTES, MAX_COLUMNS, MAX_ROWS, DatasetImportError, FormDatasetImporter, csv_safe, definition_hash, read_dataset
from .models import FormDataImportBatch
from .web_form_service import related_child_forms
from .web_form_views import get_accessible_web_form_data_or_404, get_accessible_web_form_or_404


class FormDatasetImportView(LoginRequiredMixin, View):
    template_name = "surveys/dataset_import.html"

    def form(self, request, pk):
        if not (request.user.has_perm("projects.add_formdata") or request.user.has_perm("projects.change_formdata")):
            raise PermissionDenied
        try:
            return get_accessible_web_form_or_404(request.user, pk)
        except ValidationError as exc:
            raise Http404 from exc

    def check_mode(self, request, mode):
        if mode in {"create", "upsert"} and not request.user.has_perm("projects.add_formdata"):
            raise PermissionDenied
        if mode in {"update", "upsert"} and not request.user.has_perm("projects.change_formdata"):
            raise PermissionDenied

    def parent_instance(self, request, form, batch=None):
        parent_id = batch.configuration.get("parent_id") if batch else request.GET.get("parent_id")
        if not parent_id:
            return None
        parent = get_accessible_web_form_data_or_404(request.user, parent_id)
        if not related_child_forms(parent.form).filter(pk=form.pk, active=1).exists():
            raise Http404("This form is not related to the parent submission")
        return parent

    def import_url(self, form, parent_id=None):
        url = reverse("projects:form-data-import", kwargs={"pk": form.pk})
        return url + "?" + urlencode({"parent_id": parent_id}) if parent_id else url

    def batch(self, request, form, batch_id, check_definition=True):
        batch = get_object_or_404(FormDataImportBatch, pk=batch_id, form=form, user=request.user)
        if batch.status != "imported" and batch.created_at < timezone.now() - timedelta(hours=24):
            batch.delete()
            raise Http404("This upload expired. Upload the file again.")
        if check_definition and batch.status != "imported" and batch.definition_hash != definition_hash(form):
            raise DatasetImportError("The form changed after upload. Discard this batch and upload it again.")
        return batch

    def context(self, request, form, importer, batch=None, configuration=None, prepared=None, errors=None, error="", parent_instance=None):
        defaults = {
            "mode": "create" if request.user.has_perm("projects.add_formdata") else "update",
            "match_field": "uuid", "date_format": "%Y-%m-%d", "missing_na": True,
            "mapping": importer.suggest_mapping(batch.dataset["headers"]) if batch and batch.dataset else {},
        }
        configuration = {**defaults, **(batch.configuration if batch else {}), **(configuration or {})}
        parent_columns = []
        if parent_instance and batch and batch.dataset and "_parent_id" not in configuration["mapping"]:
            parent_columns = importer.header_matches({"name": "_parent_id", "label": "Parent UUID"}, batch.dataset["headers"])
            if len(parent_columns) == 1:
                configuration["mapping"] = {**configuration["mapping"], "_parent_id": parent_columns[0]}
        row_parents = "_parent_id" in configuration["mapping"]
        mapping = configuration["mapping"]
        columns = []
        if batch and batch.dataset:
            columns = [{"index": i, "header": header, "label": f"{header} [column {i + 1}]", "sample": next((row["values"][i] for row in batch.dataset["rows"] if row["values"][i]), "")[:80]} for i, header in enumerate(batch.dataset["headers"])]
        previews = []
        for item in (prepared or [])[:20]:
            previews.append({
                "row": item["row"], "action": "Update" if item["existing"] else "Create",
                "record": item["existing"].uuid if item["existing"] else item.get("uuid") or "New submission",
                "parent": item["parent"].title if item["parent"] else "",
                "values": [{"label": importer.by_name[name]["label"] if name in importer.by_name else name, "value": value} for name, value in item["data"].items()],
            })
        notices = [{"row": item["row"], "field": name, "message": message} for item in prepared or [] for name, message in item["notices"].items()]
        mapping_rows = [{**field, "selected": mapping.get(field["name"]), "locked": bool(parent_instance and not row_parents and not parent_columns and field["name"] == "_parent_id")} for field in importer.targets]
        review_rows = {str(item["row"]): {
            "action": "Update" if item["existing"] else "Create",
            "record": item["existing"].uuid if item["existing"] else item.get("uuid") or "New submission",
            "parent": (item["parent"].title or item["parent"].uuid) if item["parent"] else "",
        } for item in prepared or []}
        return {
            "title": f"Import {form.title}", "form": form, "project": form.project,
            "batch": batch, "configuration": configuration,
            "parent_instance": parent_instance,
            "row_parents": row_parents,
            "import_url": self.import_url(form, parent_instance.uuid if parent_instance else None),
            "data_url": reverse("projects:form-data-instance", kwargs={"data_id": parent_instance.uuid}) if parent_instance else reverse("projects:data", kwargs={"pk": form.project_id}),
            "mapping_rows": mapping_rows,
            "basic_mapping_rows": [field for field in mapping_rows if field["name"] not in {"_source_id", "_match_key"}],
            "advanced_mapping_rows": [field for field in mapping_rows if field["name"] in {"_source_id", "_match_key"}],
            "import_field_count": len(importer.fields), "required_field_count": sum(bool(field["required"]) for field in importer.fields),
            "imported_count": batch.created_count + batch.updated_count if batch else 0,
            "mapping_ui": {"mode": configuration["mode"], "mapping": {key: str(value) for key, value in mapping.items()},
                           "fields": [{"name": field["name"], "locked": field["locked"]} for field in mapping_rows],
                           "columns": columns, "datasetRows": batch.dataset.get("rows", []) if batch else [],
                           "reviewRows": review_rows,
                           "maxBytes": MAX_BYTES, "hasErrors": bool(errors), "showReview": prepared is not None},
            "max_rows": MAX_ROWS, "max_columns": MAX_COLUMNS,
            "columns": columns, "match_fields": importer.match_fields,
            "prepared_count": len(prepared or []), "create_count": sum(not item["existing"] for item in prepared or []),
            "update_count": sum(bool(item["existing"]) for item in prepared or []),
            "previews": previews, "row_errors": (errors or [])[:100], "error_count": len(errors or []),
            "error": error, "show_review": prepared is not None,
            "notices": notices[:100], "notice_count": len(notices),
            "breadcrumbs": [
                {"name": "Projects", "url": reverse("projects:lists")},
                {"name": form.project.title, "url": reverse("projects:data", kwargs={"pk": form.project_id})},
                {"name": form.title, "url": "#"},
            ],
        }

    def get(self, request, pk, batch_id=None):
        form = self.form(request, pk)
        importer = FormDatasetImporter(form, request.user)
        parent = None
        try:
            batch = self.batch(request, form, batch_id) if batch_id else None
            parent = self.parent_instance(request, form, batch)
            return render(request, self.template_name, self.context(request, form, importer, batch, parent_instance=parent))
        except DatasetImportError as exc:
            return render(request, self.template_name, self.context(request, form, importer, error=str(exc), parent_instance=parent), status=400)

    def post(self, request, pk, batch_id=None):
        form = self.form(request, pk)
        importer = FormDatasetImporter(form, request.user)
        batch = None
        configuration = None
        parent = None
        try:
            if not batch_id:
                parent = self.parent_instance(request, form)
                upload = request.FILES.get("dataset")
                if not upload:
                    raise DatasetImportError("Choose a CSV or .xlsx file.")
                dataset = read_dataset(upload)
                FormDataImportBatch.objects.filter(user=request.user, completed_at__isnull=True, created_at__lt=timezone.now() - timedelta(hours=24)).delete()
                batch = FormDataImportBatch.objects.create(
                    form=form, user=request.user, filename=Path(upload.name).name[:255],
                    definition_hash=definition_hash(form), dataset=dataset,
                    configuration={"parent_id": parent.uuid} if parent else {},
                )
                return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
            batch = self.batch(request, form, batch_id, check_definition=request.POST.get("action") != "discard")
            if request.POST.get("action") == "discard":
                parent_id = batch.configuration.get("parent_id")
                if batch.status != "imported":
                    batch.delete()
                return redirect(self.import_url(form, parent_id))
            parent = self.parent_instance(request, form, batch)
            if batch.status == "imported":
                return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
            if request.POST.get("action") == "confirm":
                self.check_mode(request, batch.configuration.get("mode", "create"))
                completed = importer.commit(batch.pk, request.POST.get("confirmation_token", ""))
                messages.success(request, f"Import completed: {completed.created_count} created, {completed.updated_count} updated.")
                return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
            configuration = importer.configuration(request.POST, len(batch.dataset["headers"]))
            if parent:
                configuration["parent_id"] = parent.uuid
            self.check_mode(request, configuration["mode"])
            prepared, errors = importer.review(batch.dataset, configuration)
            configuration["confirmation_token"] = uuid.uuid4().hex
            with transaction.atomic():
                batch = get_object_or_404(FormDataImportBatch.objects.select_for_update(), pk=batch.pk, user=request.user, form=form)
                if batch.status == "imported":
                    return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
                batch.configuration = configuration
                batch.status = "previewed" if not errors else "uploaded"
                batch.save(update_fields=["configuration", "status"])
            if request.POST.get("action") == "errors":
                output = io.StringIO(newline="")
                writer = csv.writer(output)
                writer.writerow(["Row", "Field", "Error"])
                writer.writerows([error["row"], csv_safe(error["field"]), csv_safe(error["message"])] for error in errors)
                response = HttpResponse("\ufeff" + output.getvalue(), content_type="text/csv; charset=utf-8")
                response["Content-Disposition"] = 'attachment; filename="import-errors.csv"'
                return response
            return render(request, self.template_name, self.context(request, form, importer, batch, configuration, prepared, errors, parent_instance=parent))
        except DatasetImportError as exc:
            return render(request, self.template_name, self.context(request, form, importer, batch, configuration, error=str(exc), parent_instance=parent), status=400)


class FormDatasetTemplateView(FormDatasetImportView):
    def get(self, request, pk):
        form = self.form(request, pk)
        kind = request.GET.get("format", "xlsx")
        if kind not in {"csv", "xlsx"}:
            raise Http404
        importer = FormDatasetImporter(form, request.user)
        response = HttpResponse(importer.template(kind), content_type="text/csv; charset=utf-8" if kind == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="{slugify(form.title) or "form"}-template.{kind}"'
        return response

    def post(self, request, *args, **kwargs):
        return HttpResponse(status=405)
