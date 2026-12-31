"""The venue requirements' routes, mounted at ``t/<slug>/venue/`` in the ``tournament`` namespace."""

from django.urls import path

from core.locreq import setup_views, views

urlpatterns = [
    path("", views.OverviewView.as_view(), name="locreq"),
    path("order/", views.OrderView.as_view(), name="locreq_order"),
    path("setup/", setup_views.SetupView.as_view(), name="locreq_setup"),
    path("items/add/", setup_views.ItemCreateView.as_view(), name="locreq_item_add"),
    path("items/<int:pk>/edit/", setup_views.ItemUpdateView.as_view(), name="locreq_item_edit"),
    path("item-types/add/", setup_views.ItemTypeCreateView.as_view(), name="locreq_type_add"),
    path(
        "item-types/<int:pk>/edit/",
        setup_views.ItemTypeUpdateView.as_view(),
        name="locreq_type_edit",
    ),
    path("<int:pk>/", views.NodeView.as_view(), name="locreq_node"),
    path("<int:pk>/last-year/", views.LastYearView.as_view(), name="locreq_last_year"),
    path("<int:pk>/differences/", views.DifferenceView.as_view(), name="locreq_difference"),
    path("<int:pk>/complete/", views.CompleteView.as_view(), name="locreq_complete"),
    path("<int:pk>/add/", views.NodeCreateView.as_view(), name="locreq_node_add"),
    path("<int:pk>/edit/", views.NodeUpdateView.as_view(), name="locreq_node_edit"),
    path("<int:pk>/delete/", views.NodeDeleteView.as_view(), name="locreq_node_delete"),
    path("<int:pk>/lines/add/", views.LineCreateView.as_view(), name="locreq_line_add"),
    path("lines/<int:pk>/edit/", views.LineUpdateView.as_view(), name="locreq_line_edit"),
    path("lines/<int:pk>/delete/", views.LineDeleteView.as_view(), name="locreq_line_delete"),
    path("<int:pk>/teams/add/", views.TeamsCreateView.as_view(), name="locreq_teams_add"),
    path("teams/<int:pk>/edit/", views.TeamsUpdateView.as_view(), name="locreq_teams_edit"),
    path("teams/<int:pk>/delete/", views.TeamsDeleteView.as_view(), name="locreq_teams_delete"),
]
