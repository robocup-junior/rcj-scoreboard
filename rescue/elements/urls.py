"""The site element library (site admins, no tournament in the URL)."""

from django.urls import path

from rescue.elements import views

NAMESPACES = {
    "rescue_elements": [
        path("rescue-element-types/", views.LibraryView.as_view(), name="library"),
        path(
            "rescue-element-types/new/<str:league>/",
            views.LibraryEditView.as_view(),
            name="library_new",
        ),
        path(
            "rescue-element-types/<int:pk>/", views.LibraryEditView.as_view(), name="library_edit"
        ),
        path(
            "rescue-element-types/<int:pk>/copy/",
            views.LibraryCopyTypeView.as_view(),
            name="library_copy",
        ),
    ]
}
