from django.urls import path
from django.urls.resolvers import URLPattern
from rest_framework.routers import DefaultRouter
from django.contrib.auth import views as auth_views
from .v1.accounts import RegisterView, CustomTokenObtainPairView
from .v1.ohkr import *
from .v1.projects import *
from .v1.surveys_v2 import *
from .v1.form_data_v2 import *
from .v1.chat import *
from .v1.form_reactions import *
from .v1.workflows import WorkflowSyncViewSet
from .v1.language import LanguageViewSet, LanguageVersionViewSet, language_export, bulk_upload

from .v1.csv_files import ProjectCSVFileViewSet
from .v1.instance_log import InstanceLogView
app_name = 'api'


urlpatterns = [
    # Accounts
    path('v1/register', RegisterView.as_view(), name='v1.register'),
    path("v1/token/", CustomTokenObtainPairView.as_view(), name='token_obtain_pair'),

    # OHKR 
    path('v1/species', SpecieView.as_view({'get': 'lists'})),
    path('v1/species/create', SpecieView.as_view({'post': 'create'})),
    path('v1/diseases', DiseaseView.as_view({'get': 'lists'})),
    path('v1/diseases/create', DiseaseView.as_view({'post': 'create'})),
    path('v1/clinical-responses', ResponseView.as_view({'get': 'lists'})),
    path('v1/clinical-signs', ClinicalSignView.as_view({'get': 'lists'})),
    path('v1/clinical-signs/create', ClinicalSignView.as_view({'post': 'create'})),
    path('v1/specie-responses', SpecieResponseView.as_view({'get': 'lists'})),
    path("v1/specie-responses/<str:specie_id>", SpecieResponseView.as_view({"get": "retrieve"})),

    # Projects
    path('v1/projects/active', ProjectView.as_view({'get': 'active'})),
    path('v1/projects', ProjectView.as_view({'get': 'lists'})),
    path('v1/projects/<str:tags>', ProjectView.as_view({'get': 'retrieve'})),
    path('v1/project/detail/<str:pk>', ProjectView.as_view({'get': 'details'})),
    path('v1/project/information', ProjectView.as_view({'post': 'information'})),
    path('v1/project/request-access', ProjectView.as_view({'post': 'request_access'})),
    path('v1/project/<str:pk>/join/', ProjectView.as_view({'post': 'join'}), name='project-join'),
    path('v1/project/unsubscribe', ProjectView.as_view({'post': 'unsubscribe'})),
    path('v1/project/create', ProjectView.as_view({'post': 'create'})),
    path('v1/project/<str:project_id>/knowledge-base', KnowledgeBaseView.as_view({'get': 'lists'})),
    path('v1/project/<str:project_id>/knowledge-base/<str:pk>', KnowledgeBaseView.as_view({'get': 'detail'})),
    
    
    
    # Form Reactions (Decision Tree Logic)
    path('v1/form-reactions', FormReactionView.as_view({'get': 'list'})),
    path('v1/form-reactions/sync', FormReactionView.as_view({'post': 'sync'})),
    path('v1/form-reactions/<str:pk>', FormReactionView.as_view({'get': 'retrieve'})),
    

    # Form definition
    path("v1/all-form-definition/<str:project_id>",FormDefinitionView.as_view({"get": "lists", "post": "create"})),
    path("v1/form-defn-meta/<str:project_id>", FormDefinitionView.as_view({"post": "listMeta"})),
    path("v1/form-definition/<str:project_id>", FormDefinitionView.as_view({"get": "retrieve"})),
    path("v1/form-definition/detail/<str:pk>",FormDefinitionView.as_view({"get": "getForm"}),),

    # Form data
    path("v1/form-data", FormDataView.as_view({"get": "retrieve", "head": "head", "post": "create"})),
    path("v1/form-data/", FormDataView.as_view({"get": "retrieve", "head": "head", "post": "create"})),
    path("v1/form-data/<str:pk>", FormDataView.as_view({"get": "detail"})),

    # chat
    path("v1/chat/conversations", ConversationView.as_view({"get": "retrieve", "post": "create"})),
    path("v1/chat/conversations/<str:pk>/messages", ConversationView.as_view({"get": "messages", "post": "messages"})),
    path("v1/chat/conversations/<str:pk>/mark-read", ConversationView.as_view({"post": "mark_read"})),
    
    
    #Language
    path('admin/languages/<str:code>/export/', language_export, name='language-export'),
    path('admin/languages/bulk-upload/', bulk_upload, name='bulk-upload'),
    
    # Mobile app endpoints (compatible with LanguageManager)
    path('v1/languages/', LanguageViewSet.as_view({'get': 'available'}), name='available-languages'),
    path('v1/translations/<str:code>/', LanguageViewSet.as_view({'get': 'translations'}), name='language-translations'),
    
    
    path('v1/workflow-sync/', WorkflowSyncViewSet.as_view({'get': 'list', 'post': 'create'}), name='workflow-sync'),
    
    
    path("v1/instance-logs", InstanceLogView.as_view({"get": "retrieve"}), name="instance-logs",),
    


    path("v1/project/<str:project_id>/files",ProjectCSVFileViewSet.as_view({"get": "list"}),),
    path("v1/project/<str:project_id>/files/upload",ProjectCSVFileViewSet.as_view({"post": "upload"}),),
    path("v1/project/<str:project_id>/files/<str:name>/download",ProjectCSVFileViewSet.as_view({"get": "download"}),),
    path("v1/project/<str:project_id>/files/<str:name>",
        ProjectCSVFileViewSet.as_view({
            "get": "retrieve_by_name",
            "delete": "deactivate",
        }),
    ),
  
]
