from rest_framework import viewsets, status
from rest_framework.response import Response
from django.http import FileResponse, Http404

from apps.projects.models import ProjectCSVFile


class ProjectCSVFileViewSet(viewsets.ViewSet):
    """Project-scoped CSV choice-list files (uploads for now)."""

    # ------------------------------------------------------------------ #
    # GET /api/v1/project/<project_id>/files
    # ------------------------------------------------------------------ #
    def list(self, request, project_id):
        files = (
            ProjectCSVFile.objects
            .filter(project_id=project_id, is_active=True)
            .order_by("name")
        )
        return Response([self._serialize(f) for f in files])

    # ------------------------------------------------------------------ #
    # GET /api/v1/project/<project_id>/files/<name>
    # ------------------------------------------------------------------ #
    def retrieve_by_name(self, request, project_id, name=None):
        return Response(self._serialize(self._get_or_404(project_id, name)))

    # ------------------------------------------------------------------ #
    # GET /api/v1/project/<project_id>/files/<name>/download
    # ------------------------------------------------------------------ #
    def download(self, request, project_id, name=None):
        obj = self._get_or_404(project_id, name)
        if not obj.file:
            raise Http404("File has no attachment")

        etag = f'"{obj.version}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status=status.HTTP_304_NOT_MODIFIED)

        response = FileResponse(obj.file.open("rb"), content_type="text/csv")
        response["ETag"] = etag
        response["X-File-Version"] = obj.version
        response["Content-Disposition"] = (
            f'attachment; filename="{obj.name}.csv"'
        )
        return response

    # ------------------------------------------------------------------ #
    # POST /api/v1/project/<project_id>/files/upload
    # multipart: name, title?, description?, file
    # ------------------------------------------------------------------ #
    def upload(self, request, project_id):
        name = (request.data.get("name") or "").strip()
        file = request.FILES.get("file")

        if not name or not file:
            return Response(
                {"error": "name and file are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not all(c.isalnum() or c in "_-" for c in name):
            return Response(
                {"error": "name must be alphanumeric, '-' or '_' only"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            obj = ProjectCSVFile.objects.get(project_id=project_id, name=name)
            created = False
            # Replace existing file cleanly so storage doesn't bloat.
            if obj.file:
                try:
                    obj.file.delete(save=False)
                except Exception:
                    pass
            obj.title = request.data.get("title") or obj.title or name
            obj.description = request.data.get("description") or obj.description
            obj.source_type = "uploaded"
            obj.file = file
            obj.is_active = True
            if not obj.created_by_id and request.user.is_authenticated:
                obj.created_by = request.user
            obj.save()
        except ProjectCSVFile.DoesNotExist:
            obj = ProjectCSVFile.objects.create(
                project_id=project_id,
                name=name,
                title=request.data.get("title") or name,
                description=request.data.get("description") or "",
                source_type="uploaded",
                file=file,
                created_by=(
                    request.user if request.user.is_authenticated else None
                ),
            )
            created = True

        return Response(
            self._serialize(obj),
            status=(
                status.HTTP_201_CREATED if created else status.HTTP_200_OK
            ),
        )

    # ------------------------------------------------------------------ #
    # DELETE /api/v1/project/<project_id>/files/<name>
    # Soft-deactivate; the mobile app prunes it on next sync.
    # ------------------------------------------------------------------ #
    def deactivate(self, request, project_id, name=None):
        obj = self._get_or_404(project_id, name)
        obj.is_active = False
        obj.save(update_fields=["is_active", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _get_or_404(self, project_id, name):
        try:
            return ProjectCSVFile.objects.get(
                project_id=project_id, name=name, is_active=True
            )
        except ProjectCSVFile.DoesNotExist:
            raise Http404

    @staticmethod
    def _serialize(f: ProjectCSVFile):
        return {
            "name": f.name,
            "title": f.title,
            "description": f.description,
            "source_type": f.source_type,
            "version": f.version,
            "url": f.file.url if f.file else None,
            "size": f.file.size if f.file else 0,
            "updated_at": f.updated_at.isoformat() if f.updated_at else None,
        }