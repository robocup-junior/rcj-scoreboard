"""The home page."""

from django.shortcuts import redirect
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView

from core.backups.health import current_health
from core.changelog.loader import latest_release
from core.people.applications import WAITING
from core.scopes import can_create_tournaments, reviewable_requests
from core.web.landing import (
    interview_todo_lines,
    landing_tournament_url,
    review_todo_lines,
    team_cards,
    tournament_cards,
)
from soccer.referees.schedule import partition_assignments, published_assignments


class HomeView(TemplateView):
    """``/``: the caller's tasks, then the visible tournaments as cards in two groups.

    When the caller has a landing tournament (``landing_tournament``: their one own tournament,
    else the active one), a ``/`` that does not come from a page of this site goes to its
    dashboard instead, every time. The logo and the Home link send a referer from this site, so
    they still reach Home."""

    template_name = "home.html"

    def get(self, request, *args, **kwargs):
        from_inside = url_has_allowed_host_and_scheme(
            request.headers.get("referer"), allowed_hosts={request.get_host()}
        )
        if not from_inside and (url := landing_tournament_url(request.user)):
            return redirect(url)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["cards"] = tournament_cards(user)
        ctx["can_create_tournament"] = can_create_tournaments(user)
        if not user.is_authenticated:
            return ctx
        ctx["changelog_latest"] = latest_release()
        if ctx["can_create_tournament"]:
            ctx["requests_to_review"] = reviewable_requests(user).count()
        else:
            ctx["has_organizer_requests"] = user.organizer_requests.exists()
        if user.is_superuser:
            health = current_health(timezone.now())
            ctx["backup_problems"] = health.problems if health.level == "danger" else ()
        ctx["team_cards"] = team_cards(user)
        ctx["review_todo"] = review_todo_lines(user)
        ctx["interview_todo"] = interview_todo_lines(user)
        # A request someone has not decided yet stays visible here.
        ctx["pending_requests"] = list(
            user.person_records.filter(status__in=WAITING)
            .select_related("tournament")
            .order_by("-applied_at")
        )
        referee_ids = list(
            user.person_records.filter(referee__isnull=False).values_list("referee", flat=True)
        )
        if referee_ids:
            upcoming, _unscheduled, _past = partition_assignments(
                published_assignments(referee_ids)
            )
            ctx["next_match"] = upcoming[0] if upcoming else None
            ctx["upcoming_count"] = len(upcoming)
        return ctx
