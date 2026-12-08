# from django.urls import path

# from .views import generate_workflow_json

# app_name = 'workflows'

# urlpatterns = [
  
    
    
#     path(
#         "workflow/generate/<uuid:form_definition_id>/",
#         generate_workflow_json,
#         name="generate_workflow_json",
#     ),
# ]



# apps/workflows/urls.py
from django.urls import path, include
from rest_framework.routers import DefaultRouter

from .views import (
    WorkflowSyncViewSet,
    WorkflowTransitionViewSet,
    generate_workflow_json,
)

app_name = "workflows"

router = DefaultRouter()
router.register(r"workflow-sync", WorkflowSyncViewSet, basename="workflow-sync")
router.register(
    r"workflow-transitions",
    WorkflowTransitionViewSet,
    basename="workflow-transitions",
)

urlpatterns = [
    path(
        "workflow/generate/<uuid:form_definition_id>/",
        generate_workflow_json,
        name="generate_workflow_json",
    ),
    path("", include(router.urls)),
]
