"""Where a user lands after signing in with no page asked for."""

from django.conf import settings
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.roles import REVIEWER_ROLE_KEYS, ROLES, Cap
from core.scopes import can_create_tournaments
from core.team_contacts import linked_teams

#: The roles that only score interviews (``soccer.interviewer``, ``rescue.interviewer``).
INTERVIEWER_ROLE_KEYS = frozenset(
    key for key, role in ROLES.items() if role.caps == {Cap.INTERVIEW_SCORE}
)


def post_login_url(user) -> str:
    """My reviews when the user's only role is document reviewer in exactly one tournament, My
    interviews when it is interviewer there (a user who is also a host, staff, team contact,
    referee or admin, or both reviewer and interviewer, keeps the home page, which lists
    everything); else ``settings.LOGIN_REDIRECT_URL``."""
    from documents.models import Reviewer

    reviewing = set(
        Reviewer.objects.filter(user=user).values_list("league__tournament__slug", flat=True)
    )
    interviewing = set(
        StaffGrant.objects.filter(user=user, role__in=INTERVIEWER_ROLE_KEYS).values_list(
            "tournament__slug", flat=True
        )
    )
    tournaments = reviewing | interviewing
    if (
        len(tournaments) != 1
        or (reviewing and interviewing)
        or can_create_tournaments(user)
        or TournamentMembership.objects.filter(user=user).exists()
        or StaffGrant.objects.filter(user=user)
        .exclude(role__in=REVIEWER_ROLE_KEYS | INTERVIEWER_ROLE_KEYS)
        .exists()
        or linked_teams(user).exists()
        or user.referee_records.exists()
    ):
        return settings.LOGIN_REDIRECT_URL
    page = "documents:my_reviews" if reviewing else "interviews:my_interviews"
    return reverse(page, kwargs={"slug": next(iter(tournaments))})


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


def interview_todo_lines(user) -> list[dict]:
    """The home page's "You have N teams to interview" lines: one per tournament where the user
    is assigned teams they have not submitted a score for. ``[{"tournament", "count", "url"}]``."""
    from core.models import Tournament
    from interviews.interviewer import todo_count
    from interviews.models import InterviewAssignment

    if not user.is_authenticated:
        return []
    tournaments = Tournament.objects.filter(
        pk__in=InterviewAssignment.objects.filter(interviewer=user).values(
            "interview__league__tournament_id"
        ),
        is_archived=False,
    ).order_by("-start_date")
    lines = []
    for tournament in tournaments:
        if count := todo_count(user, tournament):
            url = reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})
            lines.append({"tournament": tournament, "count": count, "url": url})
    return lines
