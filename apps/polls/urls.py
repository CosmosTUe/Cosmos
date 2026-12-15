from django.urls import path

from apps.polls import views

app_name = "polls"

urlpatterns = [
    path("", views.index, name="index"),
    path("new/", views.room_new, name="room_new"),
    path("templates/", views.templates, name="templates"),
    path("templates/new/", views.template_new, name="template_new"),
    path("templates/<int:pk>/edit/", views.template_edit, name="template_edit"),
    path("<slug:slug>/", views.room_view, name="room"),
    path("<slug:slug>/state/", views.room_state, name="room_state"),
    path("<slug:slug>/panel/", views.room_panel, name="room_panel"),
    path("<slug:slug>/vote/", views.vote, name="vote"),
    path("<slug:slug>/control/", views.control, name="control"),
    path("<slug:slug>/control/state/", views.control_state, name="control_state"),
    path("<slug:slug>/control/action/", views.control_action, name="control_action"),
    path("<slug:slug>/screen/", views.screen, name="screen"),
    path("<slug:slug>/screen/live/", views.screen_fragment, name="screen_fragment"),
    path("<slug:slug>/edit/", views.room_edit, name="room_edit"),
    path("<slug:slug>/questions/new/", views.question_new, name="question_new"),
    path("<slug:slug>/questions/<int:pk>/edit/", views.question_edit, name="question_edit"),
    path("<slug:slug>/export.csv", views.export, name="export"),
]
