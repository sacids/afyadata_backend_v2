from django.urls import path
from . import views, utils
from . import ajax_datatable_views
from . import web_form_views
from . import dataset_import_views
from . import form_data_actions
from . import location_summary_views
from . import prevalence_settings_views


app_name = 'projects'

urlpatterns = [
    path('lists', views.ProjectListView.as_view(), name='lists'),
    path('show/<str:pk>', views.ProjectDetailView.as_view(), name='show'),
    path('create', views.ProjectCreateView.as_view(), name='create'),
    
    path('<str:pk>/edit', views.ProjectUpdateView.as_view(), name='edit'),
    path("<str:pk>/delete-confirm/", views.ProjectDeleteConfirmView.as_view(), name="delete-confirm"),
    path('<str:pk>/delete', views.ProjectDeleteView.as_view(), name='delete'),
    path('<str:pk>/activate', views.ProjectActivateView.as_view(), name='activate'),
    path('<str:pk>/data', views.ProjectDataView.as_view(), name='data'),

    # project members
    path('<str:pk>/members', views.ProjectMembersListView.as_view(), name='members'),
    path('<str:pk>/members/assign', views.ProjectAssignMembersView.as_view(), name='assign-members'),
    path('<str:pk>/members/<str:member_pk>/credibility-score', views.ProjectMemberCredibilityUpdateView.as_view(), name='member-credibility-score'),
    path('<str:pk>/members/<str:member_pk>/stats', views.ProjectMemberStatsView.as_view(), name='member-stats'),

    # form management
    path('forms/<str:pk>', views.SurveyListView.as_view(), name='forms'),
    path('forms/<str:pk>/upload', views.SurveyCreateView.as_view(), name='upload-form'),
    path('forms/<str:pk>/prevalence-fields', prevalence_settings_views.PrevalenceFieldsPreviewView.as_view(), name='form-prevalence-fields'),
    path('forms/<str:pk>/edit', views.SurveyUpdateView.as_view(), name='edit-form'),
    path('forms/<str:pk>/api-config', views.SurveyAPIConfig.as_view(), name='form-api-config'),
    path('forms/<str:pk>/delete', views.SurveyDeleteView.as_view(), name='delete-form'),
    path("forms/<str:pk>/definition", views.form_definition, name="form-definition"),
    path("forms/<str:pk>/fill", web_form_views.WebFormFillView.as_view(), name="form-fill"),
    path("forms/<str:pk>/fill/parents", web_form_views.WebFormParentOptionsView.as_view(), name="form-fill-parents"),

    # OHKR {Reference Data + Form Reactions}
    path('forms/<str:pk>/reference-data', views.SurveyReferenceDataView.as_view(), name='form-reference-data'),
    path('forms/<str:pk>/reactions', views.SurveyReactionView.as_view(), name='form-reactions'),
    path('forms/<str:pk>/reactions/<str:reaction_pk>/delete', views.SurveyReactionDeleteView.as_view(), name='form-reaction-delete'),

    # form data
    path('forms/<str:pk>/data', views.SurveyDataView.as_view(), name='form-data'),
    path('forms/<str:pk>/data/export', views.SurveyDataExportView.as_view(), name="form-data-export"),
    path('forms/<str:pk>/data/import', dataset_import_views.FormDatasetImportView.as_view(), name="form-data-import"),
    path('forms/<str:pk>/data/delete', form_data_actions.FormDataDeleteView.as_view(), name="form-data-delete"),
    path('forms/<str:pk>/data/import/template', dataset_import_views.FormDatasetTemplateView.as_view(), name="form-data-template"),
    path('forms/<str:pk>/data/import/<uuid:batch_id>', dataset_import_views.FormDatasetImportView.as_view(), name="form-data-import-batch"),
    path('forms/<str:data_id>/data/instance', views.SurveyDataInstanceView.as_view(), name="form-data-instance"),
    path('forms/<str:data_id>/data/edit', web_form_views.WebFormDataUpdateView.as_view(), name="form-data-edit"),
    path('forms/<str:data_id>/data/messages', views.SurveyDataMessagesView.as_view(), name="form-data-messages"),
    path('forms/<str:data_id>/data/workflow', views.SurveyDataWorkflowView.as_view(), name="form-data-workflow"),

    path('forms/<str:pk>/data/charts', views.ChartsDataView.as_view(), name='form-data-charts'),
    path('forms/<str:pk>/data/map', views.MapDataView.as_view(), name='form-data-map'),
    path('forms/<str:pk>/data/location-summary', location_summary_views.FormLocationSummaryView.as_view(), name='form-data-location-summary'),
    path("forms/<str:form_id>/data/points", views.form_points, name="form-data-point"),

    #ajax datatable views
    path('projects-datatable', ajax_datatable_views.ProjectAjaxDatatableView.as_view(), name="dt-projects"),
    path('members-datatable/<str:pk>', ajax_datatable_views.MembersAjaxDatatableView.as_view(), name="dt-members"),
    path('forms-datatable/<str:pk>', ajax_datatable_views.FormsAjaxDatatableView.as_view(), name="dt-forms"),
    
     # QR Manager
    path('<str:pk>/qr-manager/', views.ProjectQRManagerView.as_view(), name='qrmanager'),
    path('<str:pk>/qr-manager/<str:qr_code_id>/', views.ProjectQRManagerView.as_view(), name='qrmanager-detail'),
    
    # QR Code CRUD operations
    path('<str:pk>/qr-codes/create/', views.ProjectQRCodeCreateView.as_view(), name='qr-create'),
    path('<str:pk>/qr-codes/<str:qr_code_id>/update/', views.ProjectQRCodeUpdateView.as_view(), name='qr-update'),
    path('<str:pk>/qr-codes/<str:qr_code_id>/delete/', views.ProjectQRCodeDeleteView.as_view(), name='qr-delete'),
    
    # QR Code scan tracking
    path('<str:pk>/qr-codes/<str:qr_code_id>/scan/', views.ProjectQRCodeScanView.as_view(), name='qr-scan'),

    # Knowledge Base CRUD operations
    path('<str:pk>/knowledge-base/', views.ProjectKnowledgeBaseListView.as_view(), name='knowledge-base'),
    path('<str:pk>/knowledge-base/create/', views.ProjectKnowledgeBaseCreateView.as_view(), name='knowledge-base-create'),
    path('<str:pk>/knowledge-base/<str:kb_pk>/edit/', views.ProjectKnowledgeBaseUpdateView.as_view(), name='knowledge-base-edit'),
    path('<str:pk>/knowledge-base/<str:kb_pk>/delete/', views.ProjectKnowledgeBaseDeleteView.as_view(), name='knowledge-base-delete'),

    path('reference-data-datatable/<str:pk>', ajax_datatable_views.FormReferenceDataAjaxDatatableView.as_view(), name="dt-form-reference-data"),
    path('knowledge-base-datatable/<str:pk>', ajax_datatable_views.KnowledgeBaseAjaxDatatableView.as_view(), name="dt-knowledge-base"),
    
]
