"""Where a user lands after signing in with no page asked for."""

from django.conf import settings
from django.urls import reverse

from core.models import TournamentMembership
from core.people import held_permissions
from core.roles import REVIEWER_ROLE_KEYS
from core.scopes import can_create_tournaments
from core.team_contacts import linked_teams


def post_login_url(user) -> str:
    """My reviews when the user's only role is document reviewer in exactly one tournament (a
    reviewer who is also a host, staff, team contact, referee or admin keeps the home page, which
    lists everything); else ``settings.LOGIN_REDIRECT_URL``."""
    from documents.models import Reviewer

    tournaments = {
        slug
        for slug in Reviewer.objects.filter(user=user).values_list(
            "league__tournament__slug", flat=True
        )
    }
    if (
        len(tournaments) != 1
        or can_create_tournaments(user)
        or TournamentMembership.objects.filter(user=user).exists()
        or held_permissions(person__user=user)
        .exclude(role__permission__in=REVIEWER_ROLE_KEYS)
        .exists()
        or linked_teams(user).exists()
        or user.person_records.filter(referee__isnull=False).exists()
    ):
        return settings.LOGIN_REDIRECT_URL
    return reverse("documents:my_reviews", kwargs={"slug": next(iter(tournaments))})


def review_todo_lines(user) -> list[dict]:
    """The home page's "You have N reviews to do" lines: one per tournament where the user holds
    a ``Reviewer`` row and has reviews left. ``[{"tournament", "count", "changed", "url"}]``."""
    from core.models import Tournament
    from documents.models import Reviewer
    from documents.review_todo import todo_count

    if not user.is_authenticated:
        return []
    tournaments = Tournament.objects.filter(
        pk__in=Reviewer.objects.filter(user=user).values("league__tournament_id"),
        is_archived=False,
    ).order_by("-start_date")
    lines = []
    for tournament in tournaments:
        count, changed = todo_count(user, tournament)
        if count:
            url = reverse("documents:my_reviews", kwargs={"slug": tournament.slug})
            lines.append({"tournament": tournament, "count": count, "changed": changed, "url": url})
    return lines
