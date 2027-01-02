"""Schedule items that notifications track, one list per audience member.

A provider reads one tournament and returns ``Item`` rows. ``scope`` is ``("team", id)`` or
``("referee", id)``; the planner gives a person the items of every team and referee seat
their address holds. ``fp`` is the fingerprint: the facts a person is told about, as plain
JSON. A change is "the fingerprint differs from what they last knew".

Never put other contacts, phone numbers, Discord handles, referee names (in team messages),
portal tokens or results in ``fp`` or ``title``: they end up in mail bodies.

Providers register with ``@provider``. Interviews (#179) and other non-game slots plug in
the same way later.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from django.utils.functional import lazy
from django.utils.text import format_lazy
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.models import Stage
from core.notifications import reminders

PROVIDERS: list[Callable] = []


def provider(fn: Callable) -> Callable:
    PROVIDERS.append(fn)
    return fn


@dataclass
class Item:
    key: str
    scope: tuple[str, int]
    title: str  # lazy where the app words it: each reader gets it in their language
    start: datetime | None
    fp: dict
    finished: bool = False
    #: A reminder is pointless once the item is cancelled.
    cancelled: bool = False
    extra: dict = field(default_factory=dict)
    #: ``False``: not for people who only follow a team (they get public items only).
    public: bool = True
    #: What a reminder rule matches on (``core.notifications.reminders.Target``): the event category
    #: (``match``, ``shift``, ``briefing`` ...), the discipline, the league and, for a team's
    #: item, the team. ``rule_key`` is the key an item-level rule is stored under; it is
    #: shared by everyone the item concerns (``shift:12`` is every referee of match 12).
    category: str = ""
    discipline: str = ""
    league_id: int | None = None
    team_id: int | None = None
    rule_key: str = ""

    @property
    def target(self) -> reminders.Target:
        return reminders.Target(
            self.category, self.discipline, self.league_id, self.team_id, self.rule_key
        )


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def opponent_of(match, team_id) -> tuple[str, bool]:
    """``(name or placeholder text, known)`` for the other side of ``match``.

    The single place that decides whether an opponent is filled in yet. #378's
    pairing-pending matches will count as unknown here; today a bracket slot with no team
    carries its placeholder text, and the day it resolves the fingerprint changes to
    "opponent known", which the planner reports as "Your opponent is X".
    """
    home = match.home_team_id == team_id
    other = match.away_team if home else match.home_team
    placeholder = match.away_placeholder if home else match.home_placeholder
    if other is not None:
        return other.name, True
    # The fingerprint keeps the raw placeholder text, as before the publishing step: a person's
    # last known state must not read as changed just because the wording of the page changed.
    # Readable text is made where it is shown (``display_opponent``).
    if match.hide_placeholders or not placeholder:
        return "to be decided", False  # not translated: compared in the fingerprint
    return placeholder, False


def display_opponent(name: str, known: bool) -> str:
    """The opponent as a person reads it: a placeholder ("Winner of IR#2:SF1") humanized."""
    if known:
        return name
    if name == "to be decided":  # not translated
        return gettext("to be decided")
    from soccer.fixtures.labels import humanize_placeholder

    return humanize_placeholder(name)


_shown = lazy(display_opponent, str)


def _soccer_match_end(match):
    """The published end time, including the league or tournament default."""
    if match.scheduled_start is None:
        return None
    from soccer.schedule.timing import effective_match_duration

    return _iso(match.scheduled_start + effective_match_duration(match))


@provider
def soccer_team_items(tournament) -> list[Item]:
    from soccer.models import Match
    from soccer.publish.snapshot import published_view

    # Notifications only ever concern published matches (2026-11-03): unpublishing makes an
    # item "gone", which the planner already tells a person about once.
    # The published snapshot, not the working values: a plain save changes nothing here, so no
    # notice; publishing the changes does (2026-11-04).
    matches = published_view(
        Match.objects.published()
        .filter(stage__league__tournament=tournament, is_bye=False)
        .select_related(
            "field",
            "home_team",
            "away_team",
            "stage__league__schedule_overrides",
            "stage__league__tournament__schedule_template",
        )
    )
    items = []
    for match in matches:
        for team in (match.home_team_id, match.away_team_id):
            if team is None:
                continue
            name, known = opponent_of(match, team)
            items.append(
                Item(
                    key=f"soccer.match:{match.pk}:{team}",
                    scope=("team", team),
                    title=format_lazy(
                        _("Soccer match against {opponent}"), opponent=_shown(name, known)
                    ),
                    start=match.scheduled_start,
                    fp={
                        "start": _iso(match.scheduled_start),
                        "end": _soccer_match_end(match),
                        "field": match.field.name if match.field else "",
                        "opponent": name,
                        "opponent_known": known,
                        "status": match.status,
                    },
                    finished=match.status in match.REPORTED_STATUSES,
                    cancelled=match.status == match.Status.CANCELLED,
                    category=reminders.MATCH,
                    discipline="soccer",
                    league_id=match.stage.league_id,
                    team_id=team,
                    rule_key=f"soccer.match:{match.pk}",
                )
            )
    return items


@provider
def soccer_referee_items(tournament) -> list[Item]:
    from soccer.models import Match, Referee
    from soccer.publish.snapshot import published_view

    # The published version, referee assignments included (V8-9, V8-10): assigning or removing
    # a referee on a published match is an unpublished change, and the referee hears about it
    # when the host publishes. A snapshot written before assignments were part of it falls
    # back to the live assignments.
    matches = list(
        Match.objects.published()
        .filter(stage__league__tournament=tournament)
        .select_related(
            "field",
            "home_team",
            "away_team",
            "stage__league__schedule_overrides",
            "stage__league__tournament__schedule_template",
        )
        .prefetch_related("match_referees")
    )
    assigned = {}
    for match in matches:
        snap = match.published_snapshot or {}
        pairs = snap.get("referees")
        if pairs is None:
            pairs = [[mr.referee_id, mr.role] for mr in match.match_referees.all()]
        assigned[match.pk] = pairs
    referees = Referee.objects.select_related("person").in_bulk(
        {rid for pairs in assigned.values() for rid, _role in pairs}
    )
    items = []
    for match in published_view(matches):
        for referee_id, role in assigned[match.pk]:
            referee = referees.get(referee_id)
            if referee is None or not referee.active:
                continue
            if referee.person.user_id is None and not referee.person.email:
                continue
            home, away = _referee_side(match, "home"), _referee_side(match, "away")
            items.append(
                Item(
                    key=f"soccer.assign:{match.pk}:{referee_id}",
                    scope=("referee", referee_id),
                    title=format_lazy(
                        _("Refereeing {home} vs {away}"),
                        home=home if match.home_team else _shown_side(home),
                        away=away if match.away_team else _shown_side(away),
                    ),
                    start=match.scheduled_start,
                    fp={
                        "start": _iso(match.scheduled_start),
                        "end": _soccer_match_end(match),
                        "field": match.field.name if match.field else "",
                        "home": home,
                        "away": away,
                        "role": role,
                        "status": match.status,
                    },
                    finished=match.status in match.REPORTED_STATUSES,
                    cancelled=match.status == match.Status.CANCELLED,
                    category=reminders.SHIFT,
                    discipline="soccer",
                    league_id=match.stage.league_id,
                    rule_key=f"shift:{match.pk}",
                )
            )
    return items


def _referee_side(match, side: str) -> str:
    """A side as the referee notice names it: the team, else the placeholder text, or
    "Opponent to be decided" when the match hides its placeholders (V8-9)."""
    team = getattr(match, f"{side}_team")
    if team is not None:
        return team.name
    if match.hide_placeholders:
        return "Opponent to be decided"  # not translated: compared in the fingerprint
    return getattr(match, f"{side}_placeholder") or "TBD"


def _side_name(side: str) -> str:
    """A ``_referee_side`` without a team, in the reader's language; the fingerprint keeps the
    English."""
    from soccer.fixtures.labels import humanize_placeholder

    if side == "Opponent to be decided":  # not translated
        return gettext("Opponent to be decided")
    return humanize_placeholder("" if side == "TBD" else side)


_shown_side = lazy(_side_name, str)


def rescue_runs(tournament, *, drafts: bool = False):
    """The tournament's Rescue runs that have a team: those of stages that are not drafts, or,
    with ``drafts``, only those of draft stages (staff counts them, teams are told nothing).

    Rescue keeps ``Stage.status`` (V6, 2026-11-03): its runs are still gated by it."""
    from rescue.models import RescueRun

    runs = RescueRun.objects.filter(stage__league__tournament=tournament, team__isnull=False)
    if drafts:
        runs = runs.filter(stage__status=Stage.Status.DRAFT)
    else:
        runs = runs.exclude(stage__status=Stage.Status.DRAFT)
    return runs.select_related("field", "round", "stage")


def rescue_run_item(run) -> Item:
    from rescue.models import RescueRun

    return Item(
        key=f"rescue.run:{run.pk}",
        scope=("team", run.team_id),
        title=format_lazy("{}, {}", _("Rescue run"), run.round.name)
        if run.round
        else _("Rescue run"),
        start=run.start_time,
        fp={
            "start": _iso(run.start_time),
            "field": run.field.name,
            "round": run.round.name if run.round else "",
            "status": run.status,
        },
        finished=run.status in RescueRun.FINISHED_STATUSES,
        category=reminders.MATCH,
        discipline="rescue",
        league_id=run.stage.league_id,
        team_id=run.team_id,
        rule_key=f"rescue.run:{run.pk}",
    )


@provider
def rescue_run_items(tournament) -> list[Item]:
    return [rescue_run_item(run) for run in rescue_runs(tournament)]


def all_items(tournament) -> list[Item]:
    items: list[Item] = []
    for fn in PROVIDERS:
        items.extend(fn(tournament))
    return items
