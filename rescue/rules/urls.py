"""The site library of Rescue rule sets (site admins, no tournament in the URL)."""

from django.urls import path

from rescue.rules import views

NAMESPACES = {
    "rescue_rules": [
        path("rescue-rule-sets/", views.LibraryView.as_view(), name="library"),
        path("rescue-rule-sets/<int:pk>/", views.LibraryEditView.as_view(), name="library_edit"),
        path(
            "rescue-rule-sets/<int:pk>/copy/",
            views.LibraryCopyRuleSetView.as_view(),
            name="library_copy",
        ),
    ]
}
