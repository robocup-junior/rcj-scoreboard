"""Where a user lands after signing in with no page asked for."""

from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.urls import reverse
from django.utils.translation import pgettext_lazy

from core.models import OrganizerRequest, TournamentMembership
from core.people.names import shown_role_name
from core.people.service import held_permissions
from core.roles import INTERVIEWER_ROLE_KEYS, REVIEWER_ROLE_KEYS
from core.scopes import (
    TEAM_CONTACT_ROLE,
    can_create_tournaments,
    user_is_committee_anywhere,
)
from core.teams.contacts import linked_teams


def member_portal_url(user) -> str | None:
    """The team portal when the user's only link is one ``member`` contact row and they hold no
    other role or link (``own_tournament_roles``: host, reviewer, staff, referee, volunteer,
    pending volunteer or organizer request; nor admin) and the tournament is not archived or past; else None. A removed row lands on Home."""
    from core.models import TeamContact
    from core.scopes import own_tournament_roles
    from documents.portal import portal_url

    if not user.is_authenticated or not user.is_active or not user.email:
        return None
    rows = list(
        TeamContact.objects.filter(email__iexact=user.email).select_related(
            "team__league__tournament"
        )[:2]
    )
    if (
        len(rows) != 1
        or rows[0].kind != TeamContact.Kind.MEMBER
        or any(
            label != TEAM_CONTACT_ROLE
            for labels in own_tournament_roles(user).values()
            for label in labels
        )
        or can_create_tournaments(user)
        or user.organizer_requests.filter(status=OrganizerRequest.Status.PENDING).exists()
    ):
        return None
    team = rows[0].team
    tournament = team.league.tournament
    if is_over(tournament):
        return None
    return portal_url(team, tournament)


def live_tournaments(user, request=None) -> list:
    """The active tournaments ``user`` may see: happening today on their own calendar and not
    archived; public ones, plus private ones the user is linked to (``linked_tournaments``;
    admin rights alone don't count). Ordered by start date, then name. ``request``: see
    ``core.scopes._own_q``."""
    from django.db.models import Q

    from core.models import Tournament, tournament_tz
    from core.scopes import linked_tournaments

    utc_today = datetime.now(UTC).date()
    # Every zone's today lies within a day of UTC's; the exact check is per tournament below.
    nearby = Tournament.objects.filter(
        Q(is_public=True) | Q(pk__in=linked_tournaments(user, request)),
        is_archived=False,
        start_date__lte=utc_today + timedelta(days=1),
        end_date__gte=utc_today - timedelta(days=1),
    ).order_by("start_date", "name")
    return [
        t
        for t in nearby
        if tournament_status(t, datetime.now(tournament_tz(t)).date())[0] == "live"
    ]


def hosted_tournament(user):
    """The tournament a host lands in: the current one (``_current_tournament``) of those
    ``user`` hosts. None when they host none."""
    if not user.is_authenticated:
        return None
    return _current_tournament(
        memberships__user=user, memberships__role=TournamentMembership.Role.HOST
    )


def refereed_tournament(user):
    """The current tournament (``_current_tournament``) of those where ``user`` has a referee's
    My schedule. None when there is none."""
    from core.people.models import Person

    if not user.is_authenticated:
        return None
    return _current_tournament(
        referees__person__user=user, referees__person__status=Person.Status.APPROVED
    )


def _current_tournament(**filters):
    """Among the non-archived tournaments ``filters`` find, the active one (several: the
    earliest to start), else the nearest upcoming one, else the most recent past one."""
    from core.models import Tournament, tournament_tz

    found = Tournament.objects.filter(is_archived=False, **filters).order_by("start_date", "name")
    by_status = {"live": [], "upcoming": [], "past": []}
    for tournament in found:
        today = datetime.now(tournament_tz(tournament)).date()
        by_status[tournament_status(tournament, today)[0]].append(tournament)
    if by_status["live"] or by_status["upcoming"]:
        return (by_status["live"] or by_status["upcoming"])[0]
    return max(by_status["past"], key=lambda t: t.end_date, default=None)


def landing_tournament(user):
    """Where sign-in and ``/`` take ``user``, else None (Home):

    1. a host: their hosted tournament (``hosted_tournament``);
    2. the one non-archived tournament the user is linked to (``linked_tournaments``; admin
       rights alone are no link), active or not: it is their home screen;
    3. else the active one (``live_tournaments``): with several, the user's own; still not
       exactly one: None."""
    from core.scopes import linked_tournaments

    if hosted := hosted_tournament(user):
        return hosted
    own = list(linked_tournaments(user).filter(is_archived=False))
    if len(own) == 1:
        return own[0]
    live = live_tournaments(user)
    if len(live) > 1:
        live = [t for t in live if t in own]
    return live[0] if len(live) == 1 else None


def _dashboard_url(tournament) -> str:
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def landing_url(user) -> str | None:
    """Where sign-in and ``/`` take ``user``, else None (Home). Someone with a volunteer
    application and no organizer role: its volunteer page, but Home when they are a team contact
    there or linked in any way (``linked_tournaments``) to another tournament. Roles and links in
    tournaments that are over do not count; being a site or region admin always does.
    Everyone else: the dashboard of ``landing_tournament(user)``."""
    from core.scopes import linked_tournaments
    from core.web.current_things import current_applications, volunteer_page_url

    if applications := current_applications(user):
        links = linked_tournaments(user).filter(is_archived=False)
        current = [linked for linked in links if not is_over(linked)]
        if not user_is_committee_anywhere(user, current):
            tournament = applications[0].tournament
            if (
                any(other != tournament for other in current)
                or linked_teams(user).filter(league__tournament=tournament).exists()
            ):
                return None
            return volunteer_page_url(tournament)
    tournament = landing_tournament(user)
    return _dashboard_url(tournament) if tournament else None


def post_login_url(user) -> str:
    """The team portal for a member of exactly one team with no other role
    (``member_portal_url``); My reviews when the user's only role is document reviewer in
    exactly one tournament, My interviews when it is interviewer there; else (a host, or a user
    who is also staff, team contact, referee or admin, or both reviewer and interviewer, too)
    ``landing_url``; else ``settings.LOGIN_REDIRECT_URL``."""
    from documents.models import Reviewer

    if url := member_portal_url(user):
        return url
    reviewing = set(
        Reviewer.objects.filter(user=user).values_list("league__tournament__slug", flat=True)
    )
    interviewing = set(
        held_permissions(person__user=user, role__permission__in=INTERVIEWER_ROLE_KEYS).values_list(
            "person__tournament__slug", flat=True
        )
    )
    tournaments = reviewing | interviewing
    if (
        len(tournaments) != 1
        or (reviewing and interviewing)
        or can_create_tournaments(user)
        or TournamentMembership.objects.filter(user=user).exists()
        or held_permissions(person__user=user)
        .exclude(role__permission__in=REVIEWER_ROLE_KEYS | INTERVIEWER_ROLE_KEYS)
        .exists()
        or linked_teams(user).exists()
        or user.person_records.filter(referee__isnull=False).exists()
    ):
        return landing_url(user) or settings.LOGIN_REDIRECT_URL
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
    is assigned teams they have not submitted a score for. ``[{"tournament", "count", "over",
    "url"}]``; ``over``: how many of those interviews have ended (the interviewer's own to-do
    items, ``interviews.todo.own_items``)."""
    from core.models import Tournament
    from core.scopes import staff_snapshot
    from interviews.interviewer import interview_sports, todo_count
    from interviews.models import InterviewAssignment
    from interviews.todo import own_items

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
        sports = interview_sports(staff_snapshot(user, tournament))
        if count := todo_count(user, tournament, sports):
            url = reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})
            over = len(own_items(user, tournament, sports=sports))
            lines.append({"tournament": tournament, "count": count, "over": over, "url": url})
    return lines


PAST_SHOWN = 6

# The links ``own_tournament_roles`` names that are no built-in role.
_LINKS = {
    "Host": pgettext_lazy("role", "Host"),
    "Reviewer": pgettext_lazy("role", "Reviewer"),
    "Request pending": pgettext_lazy("role", "Request pending"),
    TEAM_CONTACT_ROLE: pgettext_lazy("role", "Team contact"),
}


def _shown_link(label: str) -> str:
    """A pill label of ``own_tournament_roles`` in the reader's language."""
    return str(_LINKS.get(label) or shown_role_name(label))


def tournament_status(tournament, today) -> tuple[str, int]:
    """``("live" | "upcoming" | "past", days until start)`` on the tournament's own calendar."""
    if tournament.start_date <= today <= tournament.end_date:
        return "live", 0
    if tournament.start_date > today:
        return "upcoming", (tournament.start_date - today).days
    return "past", 0


def is_over(tournament) -> bool:
    """Archived, or past on the tournament's own calendar."""
    from core.models import tournament_tz

    today = datetime.now(tournament_tz(tournament)).date()
    return tournament.is_archived or tournament_status(tournament, today)[0] == "past"


def _group(cards: list[dict]) -> dict:
    """Live now, then Upcoming soonest first, then Past newest first; the first
    ``PAST_SHOWN`` past cards stay in view, the rest go behind the disclosure."""
    live = [c for c in cards if c["status"] == "live"]
    upcoming = sorted((c for c in cards if c["status"] == "upcoming"), key=lambda c: c["days"])
    past = sorted(
        (c for c in cards if c["status"] == "past"),
        key=lambda c: c["tournament"].end_date,
        reverse=True,
    )
    return {
        "shown": live + upcoming + past[:PAST_SHOWN],
        "more_past": past[PAST_SHOWN:],
        "count": len(cards),
    }


def tournament_cards(user) -> dict:
    """The home page's card groups ``{"yours", "others"}``: each ``{"shown", "more_past",
    "count"}`` of cards ``{"tournament", "status", "days", "sports", "teams", "roles", "badge"}``
    (``badge``: what is left to do for the caller's application, else None).

    "Yours" holds the tournaments the caller is linked to, plus the private ones they see as
    an admin; "others" the rest of the visible (public) ones.
    """
    from django.db.models import Count

    from core.models import League, tournament_tz
    from core.scopes import own_tournament_roles, tournaments_visible_to
    from core.web.current_things import current_applications, todo_badge

    badges = {p.tournament_id: todo_badge(p) for p in current_applications(user)}
    roles = own_tournament_roles(user)
    tournaments = list(
        tournaments_visible_to(user).annotate(team_count=Count("leagues__teams", distinct=True))
    )
    sports: dict[int, dict[str, int]] = {}
    for row in (
        League.objects.filter(tournament__in=[t.pk for t in tournaments])
        .values("tournament_id", "league_type")
        .annotate(n=Count("pk"))
    ):
        sports.setdefault(row["tournament_id"], {})[row["league_type"]] = row["n"]
    order = [value for value, _label in League.Type.ordered_choices()]
    yours, others = [], []
    for tournament in tournaments:
        status, days = tournament_status(tournament, datetime.now(tournament_tz(tournament)).date())
        counts = sports.get(tournament.pk, {})
        card = {
            "tournament": tournament,
            "status": status,
            "days": days,
            "sports": [
                {"key": key, "label": League.Type(key).label, "leagues": counts[key]}
                for key in order
                if key in counts
            ],
            "teams": tournament.team_count,
            "roles": [_shown_link(label) for label in roles.get(tournament.pk, [])],
            "badge": badges.get(tournament.pk),
        }
        mine = tournament.pk in roles or not tournament.is_public
        (yours if mine else others).append(card)
    return {"yours": _group(yours), "others": _group(others)}


def team_cards(user) -> dict:
    """The home page's "Your teams": one card per ``linked_teams`` team, grouped like
    ``tournament_cards`` (``{"shown", "more_past", "count"}``). Each card is ``{"team",
    "tournament", "league", "status", "days", "next_item", "url"}``; ``next_item`` is the team's
    first upcoming schedule entry or None, ``url`` its portal."""
    from core.models import tournament_tz
    from core.teams.schedule import team_schedule
    from documents.portal import portal_url

    teams = linked_teams(user).order_by("league__tournament__start_date", "league__order", "name")
    cards = []
    for team in teams:
        tournament = team.league.tournament
        status, days = tournament_status(tournament, datetime.now(tournament_tz(tournament)).date())
        upcoming = [] if status == "past" else team_schedule(team)["upcoming"]
        cards.append(
            {
                "team": team,
                "tournament": tournament,
                "league": team.league,
                "status": status,
                "days": days,
                "next_item": upcoming[0] if upcoming else None,
                "url": portal_url(team, tournament),
            }
        )
    # ``_group``'s sorts are stable, so teams of one tournament keep league order and name.
    return _group(cards)
