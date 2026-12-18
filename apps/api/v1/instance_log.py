# api/v1/instance_log.py
"""
InstanceLog sync endpoint.

Reuses FormDataView's permission pipeline (`_build_queryset`) so that a user
only ever sees logs whose `record_uuid` (lineage root) maps to a FormData
record they are already permitted to sync.

Request shape mirrors FormDataView:
    GET /api/v1/instance-logs/?project_id=<uuid>
                              &modified_after=<iso8601>
                              &record_uuids=<uuid1>,<uuid2>
                              &page=<n>&page_size=<n>

Response shape mirrors FormDataView's paginated shape (FormDataPagination):
    { count, next, previous, results: [InstanceLog, ...] }
    + X-Total-Count / X-Page / X-Page-Size headers
"""

import logging
import traceback
from django.db.models import CharField, F, Value
from django.db.models.functions import Coalesce, NullIf
from rest_framework import serializers, status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication

from apps.audit.models import InstanceLog
from .form_data_v2 import FormDataPagination, FormDataView


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Serializer (kept inline as requested)
# ---------------------------------------------------------------------------
class InstanceLogSyncSerializer(serializers.ModelSerializer):
    actor_username = serializers.CharField(
        source="actor.username", read_only=True, default=""
    )

    class Meta:
        model = InstanceLog
        fields = [
            "id",
            "record_uuid",
            "instance_uuid",
            "actor",
            "actor_username",
            "actor_name",
            "action_type",
            "action_code",
            "action_label",
            "description",
            "payload",
            "workflow_action_log",
            "created_at",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------------
# ViewSet — retrieve only
# ---------------------------------------------------------------------------
class InstanceLogView(viewsets.ViewSet):
    """
    GET /api/v1/instance-logs/

    The permission gate is the *same* one FormDataView uses. We never accept a
    client-supplied list of permitted records; the server computes the
    permitted FormData set, derives lineage roots from it, and returns the
    logs for those lineages.
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    pagination_class = FormDataPagination

    def retrieve(self, request):
        try:
            # ----------------------------------------------------------
            # 1. Reuse FormDataView's full permission pipeline.
            #    Enforces: project_id required, project access check,
            #    admin bypass, ODK filter matrix, modified_after / uuids
            #    sync modifiers — everything.
            # ----------------------------------------------------------
            fd_view = FormDataView()
            permitted_qs = fd_view._build_queryset(request)

            # ----------------------------------------------------------
            # 2. Derive lineage roots (original_uuid or uuid) from the
            #    permitted FormData set as a single SQL subquery.
            #
            #    Coalesce(NullIf(original_uuid, ''), uuid)
            #    → treats both NULL and empty string as "no parent"
            #    → yields the root uuid for every permitted record
            #
            #    .order_by() clears FormDataView's default ordering so it
            #    doesn't bleed into the subquery.
            # ----------------------------------------------------------
            
            permitted_lineages = (
                permitted_qs
                .order_by()
                .annotate(
                    lineage=Coalesce(
                        NullIf(F("original_uuid"), Value("")),
                        F("uuid"),
                        output_field=CharField(),        # ← add this
                    )
                )
                .values_list("lineage", flat=True)
            )

            logs_qs = InstanceLog.objects.filter(
                record_uuid__in=permitted_lineages
            )

            # ----------------------------------------------------------
            # 3. Optional narrowing: client may send its on-device
            #    record_uuids to fetch history only for records it has.
            #    Cannot widen the set — still ANDed with permitted_lineages.
            # ----------------------------------------------------------
            record_uuids = fd_view._parse_uuid_list(
                request.query_params.get("record_uuids")
            )
            if record_uuids:
                logs_qs = logs_qs.filter(record_uuid__in=record_uuids)

            # ----------------------------------------------------------
            # 4. Incremental sync. Logs are immutable, so "modified_after"
            #    is really "created_after". Same param name as FormDataView
            #    for client-side consistency.
            # ----------------------------------------------------------
            modified_after = fd_view._parse_modified_after(
                request.query_params.get("modified_after")
            )
            if modified_after is not None:
                logs_qs = logs_qs.filter(created_at__gt=modified_after)

            # ----------------------------------------------------------
            # 5. Order ASC — matches FormDataView convention so the
            #    client's cursor walk (max(created_at) watermark) advances
            #    correctly across pages.
            # ----------------------------------------------------------
            logs_qs = (
                logs_qs
                .select_related("actor")
                .order_by("created_at", "id")
            )

            # ----------------------------------------------------------
            # 6. Paginate with the same paginator FormDataView uses.
            # ----------------------------------------------------------
            paginator = self.pagination_class()
            page = paginator.paginate_queryset(logs_qs, request, view=self)
            serializer = InstanceLogSyncSerializer(page, many=True)
            return paginator.get_paginated_response(serializer.data)

        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except PermissionError as exc:
            return Response(
                {"success": False, "message": str(exc)},
                status=status.HTTP_403_FORBIDDEN,
            )
            
        except Exception:
            logger.exception("Failed to retrieve instance logs")
            traceback.print_exc()   # ← also goes to console in dev
            return Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)