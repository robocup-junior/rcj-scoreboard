"""The site interview template library: no tournament in the URL, site admins only."""

from django.urls import path

from interviews import site_views

urlpatterns = [
    path("interview-templates/", site_views.LibraryView.as_view(), name="library"),
    path("interview-templates/new/", site_views.LibraryNewView.as_view(), name="library_new"),
    path(
        "interview-templates/<int:pk>/", site_views.LibraryEditView.as_view(), name="library_edit"
    ),
    path(
        "interview-templates/<int:pk>/copy/",
        site_views.LibraryCopyRowView.as_view(),
        name="library_copy",
    ),
    path(
        "interview-templates/<int:pk>/delete/",
        site_views.LibraryDeleteView.as_view(),
        name="library_delete",
    ),
]
