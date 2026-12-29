"""The progress rings. "Done" is each area's own rule, and a ring counts only the leagues in
which the viewer holds the capability of the page it links to. A ring with nothing to count is
left out."""

from dataclasses import dataclass

from django.db.models import Count, Exists, F, OuterRef, Q
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.models import Person, tournament_tz
from core.people.applications import WAITING
from core.roles import Cap
from core.setup import wizard
from documents.coverage import counting_reviews_qs
from documents.models import Document, ReviewBlock, Submission
from inspection.nav import HUB_CAPS, HUB_SPORTS
from inspection.service import day_bounds
from inspection.status import rows as inspection_rows
from interviews.models import Interview
from interviews.status import counting_scores_qs
from rescue.models import RescueRun
from soccer.models import Match


@dataclass
class Ring:
    label: str
    done: int
    total: int | None  # None: a plain count, with nothing to reach
    url: str
    note: str = ""
    #: The document whose deadline comes next (``deadline_label`` shows it in its zone).
    deadline: Document | None = None

    @property
    def percent(self) -> int:
        return round(100 * self.done / self.total) if self.total else 0

    @property
    def complete(self) -> bool:
        return self.total is not None and self.done >= self.total


@dataclass
class _Scope:
    tournament: object
    staff: object
    leagues: list
    team_counts: dict
    now: object
    #: The to-do list's loaded rows, so nothing is judged twice in a request.
    data: dict
    phase: str  # ``core.web.landing.tournament_status``: "upcoming", "live" or "past"

    def held(self, *caps, sports=None) -> list:
        """The leagues (of ``sports``) in which the viewer holds any of ``caps``."""
        return [
            league
            for league in self.leagues
            if (sports is None or league.league_type in sports)
            and any(cap in self.staff.caps(league) for cap in caps)
        ]

    def url(self, name: str, query: str = "") -> str:
        return reverse(name, kwargs={"slug": self.tournament.slug}) + query

    @property
    def today(self):
        return self.now.astimezone(tournament_tz(self.tournament)).date()


def rings(tournament, *, phase, staff, todo_ctx) -> list[Ring]:
    scope = _Scope(
        tournament,
        staff,
        todo_ctx.leagues,
        todo_ctx.team_counts,
        todo_ctx.now,
        todo_ctx.data,
        phase,
    )
    if phase == "upcoming":
        found = [_setup(scope), _documents_in(scope), _volunteers(scope), _teams(scope)]
    elif phase == "live":
        found = [_inspection(scope), _reviews(scope), _interviews(scope), _matches(scope)]
        found.append(_runs(scope))
    else:
        # No inspection: a daily check has no honest total for the whole tournament.
        found = [_matches(scope), _runs(scope), _interviews(scope), _reviews(scope)]
    return [ring for ring in found if ring is not None and (ring.total != 0 or ring.done)]


def _setup(scope) -> Ring | None:
    tournament = scope.tournament
    if Cap.TOURNAMENT_SETTINGS not in scope.staff.caps() or not wizard.enabled(tournament):
        return None
    total, left = len(wizard.STEPS), wizard.open_count(tournament)
    url = wizard.page_url(tournament, wizard.normalized(tournament, wizard.position(tournament)))
    note = (
        ngettext("%(count)s step open", "%(count)s steps open", left) % {"count": left}
        if left
        else _("All steps done")
    )
    return Ring(_("Setup steps done"), total - left, total, url, note)


def _on_documents(leagues):
    return Document.objects.on().filter(league__in=leagues)


def _handed_in(documents):
    return Submission.objects.filter(
        document__in=documents,
        team__league=F("document__league"),
        submitted_at__isnull=False,
    )


def _documents_in(scope) -> Ring | None:
    leagues = scope.held(Cap.DOCS_CONFIGURE)
    if not leagues:
        return None
    documents = list(_on_documents(leagues).order_by("default_deadline", "pk"))
    total = sum(scope.team_counts.get(d.league_id, 0) for d in documents)
    if not total:
        return None
    done = _handed_in(documents).count()
    ahead = next(
        (
            d
            for d in documents
            if d.default_deadline
            and d.default_deadline > scope.now
            and scope.team_counts.get(d.league_id)
        ),
        None,
    )
    return Ring(
        _("Documents submitted"),
        done,
        total,
        scope.url("documents:submissions"),
        _("Next deadline")
        if ahead
        else ngettext("%(count)s missing", "%(count)s missing", total - done)
        % {"count": total - done},
        ahead,
    )


def _reviews(scope) -> Ring | None:
    leagues = scope.held(Cap.DOCS_CONFIGURE)
    if not leagues:
        return None
    # Only a hand-in of a document with a rubric can be reviewed.
    handed = _handed_in(_on_documents(leagues)).filter(
        Exists(ReviewBlock.objects.filter(document=OuterRef("document")))
    )
    counts = handed.aggregate(
        total=Count("pk"),
        done=Count("pk", filter=Q(Exists(counting_reviews_qs(submission=OuterRef("pk"))))),
    )
    left = counts["total"] - counts["done"]
    return Ring(
        _("Documents reviewed"),
        counts["done"],
        counts["total"],
        scope.url("documents:submissions"),
        ngettext("%(count)s to review", "%(count)s to review", left) % {"count": left}
        if left
        else _("All reviewed"),
    )


def _interviews(scope) -> Ring | None:
    """``interviews.status.progress`` over the viewer's interviews, in two queries."""
    leagues = scope.held(Cap.INTERVIEWS_CONFIGURE, sports=HUB_SPORTS)
    if not leagues:
        return None
    interviews = list(Interview.objects.filter(league__in=leagues))
    total = sum(scope.team_counts.get(i.league_id, 0) * i.interviewers_per_team for i in interviews)
    if not total:
        return None
    scored = dict(
        counting_scores_qs(*interviews).values_list("interview").annotate(n=Count("pk")).order_by()
    )
    # Capped per interview: extra scores in one league hide nothing missing in another.
    done = sum(
        min(scored.get(i.pk, 0), scope.team_counts.get(i.league_id, 0) * i.interviewers_per_team)
        for i in interviews
    )
    left = total - done
    return Ring(
        _("Interview scores"),
        done,
        total,
        scope.url("interviews:hub"),
        ngettext("%(count)s to go", "%(count)s to go", left) % {"count": left}
        if left
        else _("All scored"),
    )


def _inspection(scope) -> Ring | None:
    """Teams with every inspection point passed today, as the Inspection page judges them."""
    leagues = scope.held(*HUB_CAPS, sports=HUB_SPORTS)
    if not leagues:
        return None
    # The to-do list has already judged the leagues with a "before each" point.
    judged, found = scope.data.get("inspection_rows", (frozenset(), []))
    wanted = {league.pk for league in leagues}
    rows = [row for row in found if row.league.pk in wanted]
    rest = [league for league in leagues if league.pk not in judged]
    rows += inspection_rows(scope.tournament, rest, now=scope.now)
    cleared: dict[int, bool] = {}
    for row in rows:
        cleared[row.team.pk] = cleared.get(row.team.pk, True) and row.status == "ok"
    done, total = sum(cleared.values()), len(cleared)
    left = total - done
    return Ring(
        _("Inspection cleared"),
        done,
        total,
        scope.url("inspection:hub"),
        ngettext("%(count)s team left", "%(count)s teams left", left) % {"count": left}
        if left
        else _("Every team cleared"),
    )


def _today_only(scope, queryset, field: str):
    if scope.phase != "live":
        return queryset
    start, end = day_bounds(scope.today, tournament_tz(scope.tournament))
    return queryset.filter(**{f"{field}__gte": start, f"{field}__lt": end})


def _matches(scope) -> Ring | None:
    leagues = scope.held(Cap.RESULTS_ENTER, sports=("soccer",))
    if not leagues:
        return None
    matches = Match.objects.filter(stage__league__in=leagues, is_bye=False).exclude(
        status=Match.Status.CANCELLED
    )
    counts = _today_only(scope, matches, "scheduled_start").aggregate(
        total=Count("pk"), done=Count("pk", filter=Q(status__in=Match.REPORTED_STATUSES))
    )
    left = counts["total"] - counts["done"]
    live = scope.phase == "live"
    return Ring(
        _("Results entered today") if live else _("Matches played"),
        counts["done"],
        counts["total"],
        scope.url("soccer:results_entry", f"?date={scope.today.isoformat() if live else 'all'}"),
        ngettext("%(count)s without a result", "%(count)s without a result", left) % {"count": left}
        if left
        else _("Every match has a result"),
    )


def _runs(scope) -> Ring | None:
    leagues = scope.held(Cap.SCHEDULE_VIEW, sports=("rescue",))
    if not leagues:
        return None
    runs = RescueRun.objects.filter(stage__league__in=leagues)
    counts = _today_only(scope, runs, "start_time").aggregate(
        total=Count("pk"),
        done=Count("pk", filter=Q(status__in=RescueRun.FINISHED_STATUSES)),
    )
    left = counts["total"] - counts["done"]
    return Ring(
        _("Runs finished today") if scope.phase == "live" else _("Runs finished"),
        counts["done"],
        counts["total"],
        scope.url("tournament:calendar"),
        ngettext("%(count)s to run", "%(count)s to run", left) % {"count": left}
        if left
        else _("Every run finished"),
    )


def _volunteers(scope) -> Ring | None:
    # With the slot manager, volunteers apply there: this area is off.
    if Cap.TOURNAMENT_SETTINGS not in scope.staff.caps() or scope.tournament.uses_slot_manager:
        return None
    counts = Person.objects.filter(tournament=scope.tournament).aggregate(
        approved=Count("pk", filter=Q(status=Person.Status.APPROVED)),
        waiting=Count("pk", filter=Q(status__in=WAITING)),
    )
    waiting = counts["waiting"]
    return Ring(
        _("Volunteers approved"),
        counts["approved"],
        counts["approved"] + waiting,
        scope.url("tournament:applications"),
        ngettext("%(count)s waiting for approval", "%(count)s waiting for approval", waiting)
        % {"count": waiting}
        if waiting
        else _("Nobody is waiting"),
    )


def _teams(scope) -> Ring | None:
    teams = sum(
        scope.team_counts.get(league.pk, 0) for league in scope.leagues if scope.staff.caps(league)
    )
    if not teams:
        return None
    return Ring(_("Teams registered"), teams, None, scope.url("tournament:team_list_all"))
