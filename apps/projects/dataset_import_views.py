"""Dataset upload, mapping, validation preview and confirmation views."""

import csv
from datetime import timedelta
import io
from pathlib import Path
import uuid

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
from .web_form_views import get_accessible_web_form_or_404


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

    def batch(self, request, form, batch_id, check_definition=True):
        batch = get_object_or_404(FormDataImportBatch, pk=batch_id, form=form, user=request.user)
        if batch.status != "imported" and batch.created_at < timezone.now() - timedelta(hours=24):
            batch.delete()
            raise Http404("This upload expired. Upload the file again.")
        if check_definition and batch.status != "imported" and batch.definition_hash != definition_hash(form):
            raise DatasetImportError("The form changed after upload. Discard this batch and upload it again.")
        return batch

    def context(self, request, form, importer, batch=None, configuration=None, prepared=None, errors=None, error=""):
        configuration = configuration or (batch.configuration if batch and batch.configuration else {
            "mode": "create" if request.user.has_perm("projects.add_formdata") else "update",
            "match_field": "uuid", "date_format": "%Y-%m-%d", "missing_na": True,
            "mapping": importer.suggest_mapping(batch.dataset["headers"]) if batch and batch.dataset else {},
        })
        mapping = configuration["mapping"]
        columns = []
        if batch and batch.dataset:
            columns = [{"index": i, "label": f"{header} [column {i + 1}]", "sample": next((row["values"][i] for row in batch.dataset["rows"] if row["values"][i]), "")[:80]} for i, header in enumerate(batch.dataset["headers"])]
        previews = []
        for item in (prepared or [])[:20]:
            previews.append({
                "row": item["row"], "action": "Update" if item["existing"] else "Create",
                "record": item["existing"].uuid if item["existing"] else "New submission",
                "parent": item["parent"].title if item["parent"] else "",
                "values": [{"label": importer.by_name[name]["label"] if name in importer.by_name else name, "value": value} for name, value in item["data"].items()][:6],
            })
        mapping_rows = [{**field, "selected": mapping.get(field["name"])} for field in importer.targets]
        stage = 4 if batch and batch.status == "imported" else 3 if prepared is not None else 2 if batch else 1
        return {
            "title": f"Import {form.title}", "form": form, "project": form.project,
            "batch": batch, "configuration": configuration,
            "mapping_rows": mapping_rows,
            "import_field_count": len(importer.fields), "required_field_count": sum(bool(field["required"]) for field in importer.fields),
            "imported_count": batch.created_count + batch.updated_count if batch else 0,
            "stage": stage, "steps": [{"number": i, "label": label} for i, label in enumerate(["Upload", "Map columns", "Review", "Complete"], 1)],
            "mapping_ui": {"mode": configuration["mode"], "mapping": {key: str(value) for key, value in mapping.items()},
                           "fields": [{"name": field["name"], "label": field["label"], "metadata": field["type"] == "metadata"} for field in mapping_rows],
                           "columns": columns, "maxBytes": MAX_BYTES, "hasErrors": bool(errors), "showReview": prepared is not None},
            "max_rows": MAX_ROWS, "max_columns": MAX_COLUMNS,
            "columns": columns, "match_fields": importer.match_fields,
            "prepared_count": len(prepared or []), "create_count": sum(not item["existing"] for item in prepared or []),
            "update_count": sum(bool(item["existing"]) for item in prepared or []),
            "previews": previews, "row_errors": (errors or [])[:100], "error_count": len(errors or []),
            "error": error, "show_review": prepared is not None,
            "breadcrumbs": [
                {"name": "Projects", "url": reverse("projects:lists")},
                {"name": form.project.title, "url": reverse("projects:data", kwargs={"pk": form.project_id})},
                {"name": form.title, "url": "#"},
            ],
        }

    def get(self, request, pk, batch_id=None):
        form = self.form(request, pk)
        importer = FormDatasetImporter(form, request.user)
        try:
            batch = self.batch(request, form, batch_id) if batch_id else None
            return render(request, self.template_name, self.context(request, form, importer, batch))
        except DatasetImportError as exc:
            return render(request, self.template_name, self.context(request, form, importer, error=str(exc)), status=400)

    def post(self, request, pk, batch_id=None):
        form = self.form(request, pk)
        importer = FormDatasetImporter(form, request.user)
        batch = None
        configuration = None
        try:
            if not batch_id:
                upload = request.FILES.get("dataset")
                if not upload:
                    raise DatasetImportError("Choose a CSV or .xlsx file.")
                dataset = read_dataset(upload)
                FormDataImportBatch.objects.filter(user=request.user, completed_at__isnull=True, created_at__lt=timezone.now() - timedelta(hours=24)).delete()
                batch = FormDataImportBatch.objects.create(
                    form=form, user=request.user, filename=Path(upload.name).name[:255],
                    definition_hash=definition_hash(form), dataset=dataset,
                )
                return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
            batch = self.batch(request, form, batch_id, check_definition=request.POST.get("action") != "discard")
            if request.POST.get("action") == "discard":
                if batch.status != "imported":
                    batch.delete()
                return redirect("projects:form-data-import", pk=form.pk)
            if batch.status == "imported":
                return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
            if request.POST.get("action") == "confirm":
                self.check_mode(request, batch.configuration.get("mode", "create"))
                completed = importer.commit(batch.pk, request.POST.get("confirmation_token", ""))
                messages.success(request, f"Import completed: {completed.created_count} created, {completed.updated_count} updated.")
                return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
            configuration = importer.configuration(request.POST, len(batch.dataset["headers"]))
            self.check_mode(request, configuration["mode"])
            prepared, errors = importer.review(batch.dataset, configuration)
            configuration["confirmation_token"] = uuid.uuid4().hex
            with transaction.atomic():
                batch = get_object_or_404(FormDataImportBatch.objects.select_for_update(), pk=batch.pk, user=request.user, form=form)
                if batch.status == "imported":
                    return redirect("projects:form-data-import-batch", pk=form.pk, batch_id=batch.pk)
                batch.configuration = configuration
                batch.status = "validated" if not errors else "uploaded"
                batch.save(update_fields=["configuration", "status"])
            if request.POST.get("action") == "errors":
                output = io.StringIO(newline="")
                writer = csv.writer(output)
                writer.writerow(["Row", "Field", "Error"])
                writer.writerows([error["row"], csv_safe(error["field"]), csv_safe(error["message"])] for error in errors)
                response = HttpResponse("\ufeff" + output.getvalue(), content_type="text/csv; charset=utf-8")
                response["Content-Disposition"] = 'attachment; filename="import-errors.csv"'
                return response
            return render(request, self.template_name, self.context(request, form, importer, batch, configuration, prepared, errors))
        except DatasetImportError as exc:
            return render(request, self.template_name, self.context(request, form, importer, batch, configuration, error=str(exc)), status=400)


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
