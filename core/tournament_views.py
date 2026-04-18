"""HTML class-based views for tournament CRUD (issue #10).

Only the dashboard lives here after Task 4. Create / update / delete
arrive in Tasks 5-7.
"""

from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.scopes import can_edit_tournament


def _nav_items(tournament):
    """Left-nav entries for the tournament frame.

    Each tuple is (label, url_name or None, enabled: bool). Items whose
    downstream views do not yet exist render as disabled placeholders.
    Downstream issues (#11 / #12 / #13 / #27 / #28 / #30) flip `enabled`
    to True and point url_name at their concrete route.
    """
    return [
        ("Dashboard", "tournament:dashboard", True),
        ("Venues", None, False),  # #13
        ("Leagues", None, False),  # #11
        ("Stages", None, False),  # #11
        ("Teams", None, False),  # #12
        ("Referees", None, False),  # #17
        ("Schedule", None, False),  # #26
        ("Matches", None, False),  # #27 / #28
        ("Standings", None, False),  # #30
        ("Publish", None, False),  # #30 (is_public toggle)
    ]


class TournamentDashboardView(PublicOrMemberMixin, TemplateView):
    """Tournament landing page at /t/<slug>/.

    Visible per PublicOrMemberMixin semantics (#9): private tournaments
    404 for non-members. Host-only action buttons are conditionally
    rendered in the template via ``can_edit``.
    """

    template_name = "tournament/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["leagues"] = self.tournament.leagues.order_by("order", "name")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx
