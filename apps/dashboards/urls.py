from django.urls import path

from . import views

urlpatterns = [
    path("variables-importantes/", views.important_variables, name="important_variables"),
    path("explorador/", views.explorer, name="explorer"),
    path("explorador/opciones/", views.explorer_options, name="explorer_options"),
    path("icav/", views.weekly_charts, name="weekly_charts"),
    path("slop/", views.slop_report, name="slop_report"),
    path("slop/exportar/", views.slop_export, name="slop_export"),
]
