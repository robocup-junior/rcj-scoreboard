"""The Roles area's tab bar (Roles, Qualifications, Permissions) and the Permissions tab.

Each tab is its own page, swapped in place by ``tab_swap.js``; the area name "Roles" is the
heading on every one (docs/DESIGN.md, ``{% page_tabs %}``).
"""

from django.views.generic import TemplateView

from core.people.role_tokens import role_names
from core.people.service import may_edit_roles
from core.roles import CAP_LABELS, ROLES, SPORTS_ORDERED, Cap
from core.views.role_gates import RolesPageGate
from core.web.ui import tab_items

# (key, label, view name), in tab order.
ROLES_TABS = (
    ("roles", "Roles", "tournament:roles"),
    ("qualifications", "Qualifications", "tournament:qualifications"),
    ("permissions", "Permissions", "tournament:role_permissions"),
)


class RolesTabsMixin:
    """Puts the tab bar in the context; ``active_tab`` is the key of the page's own tab.
    Qualifications are organizers-only (``RoleEditGate``), so only organizers get that tab."""

    active_tab = ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        organizer = may_edit_roles(self.request.user, self.tournament)
        spec = [t for t in ROLES_TABS if organizer or t[0] != "qualifications"]
        ctx["tabs"] = tab_items(self.request, spec, self.active_tab, slug=self.tournament.slug)
        return ctx


class RolePermissionsView(RolesPageGate, RolesTabsMixin, TemplateView):
    """What each built-in role can do, generated from the roles defined in code."""

    template_name = "people/permissions.html"
    active_tab = "permissions"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        names = role_names(self.tournament)
        role_groups = [
            {
                "sport": sport.label,
                # By the name each has here (organizers may rename them on the Roles tab).
                "roles": [
                    {"name": names[r.key], "summary": r.summary, "caps": r.caps}
                    for r in ROLES.values()
                    if r.sport == sport
                ],
            }
            for sport in SPORTS_ORDERED
        ]
        ctx["role_groups"] = role_groups
        ctx["capability_rows"] = [
            {
                "label": CAP_LABELS[cap],
                "cells": [cap in role["caps"] for group in role_groups for role in group["roles"]],
            }
            for cap in Cap
        ]
        return ctx
