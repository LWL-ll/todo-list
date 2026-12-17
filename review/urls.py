from django.urls import path

from . import ai_views, planning_views, resource_views, views


app_name = "review"

urlpatterns = [
    path("", views.knowledge_tree, name="knowledge_tree"),
    path("subjects/new/", views.create_subject, name="create_subject"),
    path("subjects/<int:subject_id>/mindmap/", views.knowledge_tree, name="subject_mindmap"),
    path("subjects/<int:subject_id>/nodes/new/", views.edit_node, name="create_node"),
    path("subjects/<int:subject_id>/knowledge-map/", views.mindmap_edit, name="mindmap_edit"),
    path("knowledge/<int:pk>/", views.knowledge_detail, name="knowledge_detail"),
    path("knowledge/<int:pk>/mastery/", views.update_node_mastery, name="update_node_mastery"),
    path("knowledge/<int:pk>/edit/", views.edit_node, name="edit_node"),
    path("knowledge/<int:parent_id>/children/new/", views.edit_node, name="create_child"),
    path("knowledge/<int:node_id>/tasks/new/", views.edit_task, name="create_linked_task"),
    path("knowledge/<int:node_id>/resources/new/", resource_views.edit_resource, name="create_linked_resource"),
    path("tasks/", views.task_list, name="task_list"),
    path("tasks/new/", views.edit_task, name="create_task"),
    path("tasks/<int:pk>/edit/", views.edit_task, name="edit_task"),
    path("tasks/<int:pk>/status/", views.update_task_status, name="update_task_status"),
    path("planning/", planning_views.planning, name="planning"),
    path("planning/timeline/", planning_views.learning_timeline, name="learning_timeline"),
    path("planning/inbox/", planning_views.task_inbox, name="task_inbox"),
    path("planning/tasks/<int:pk>/schedule/", planning_views.schedule_task, name="schedule_task"),
    path("planning/tasks/<int:pk>/status/", planning_views.planner_task_status, name="planner_task_status"),
    path("planning/exams/new/", planning_views.edit_exam, name="create_exam"),
    path("planning/exams/<int:pk>/edit/", planning_views.edit_exam, name="edit_exam"),
    path("planning/phases/new/", planning_views.edit_phase, name="create_phase"),
    path("planning/phases/<int:pk>/edit/", planning_views.edit_phase, name="edit_phase"),
    path("ai-review/", ai_views.ai_review, name="ai_review"),
    path("resources/", resource_views.resource_list, name="resource_list"),
    path("resources/import/", resource_views.resource_import, name="resource_import"),
    path("resources/new/", resource_views.edit_resource, name="create_resource"),
    path("resources/<int:pk>/", resource_views.resource_detail, name="resource_detail"),
    path("resources/<int:pk>/edit/", resource_views.edit_resource, name="edit_resource"),
    path("search/", views.global_search, name="global_search"),
]
