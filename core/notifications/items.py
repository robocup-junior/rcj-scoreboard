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

from core.models import Stage
from core.visibility import Visibility

PROVIDERS: list[Callable] = []


def provider(fn: Callable) -> Callable:
    PROVIDERS.append(fn)
    return fn


@dataclass
class Item:
    key: str
    scope: tuple[str, int]
    title: str
    start: datetime | None
    fp: dict
    finished: bool = False
    #: A reminder is pointless once the item is cancelled.
    cancelled: bool = False
    extra: dict = field(default_factory=dict)
    #: Minutes before the start to remind; ``None``: the tournament's own lead (#435).
    lead_minutes: int | None = None
    #: ``False``: not for people who only follow a team (they get public items only).
    public: bool = True
    #: ``briefing``, ``shift`` or ``match``: which several-reminders list applies (S16);
    #: ``""`` keeps the one lead time. See ``core.reminders``.
    kind: str = ""
    #: Fixed reminder times of a one-off event, whatever its start.
    absolute: tuple = ()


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
        return "to be decided", False
    return placeholder, False


def display_opponent(name: str, known: bool) -> str:
    """The opponent as a person reads it: a placeholder ("Winner of IR#2:SF1") humanized."""
    if known:
        return name
    from soccer.fixtures.labels import humanize_placeholder

    return humanize_placeholder(name)


@provider
def soccer_team_items(tournament) -> list[Item]:
    from soccer.models import Match
    from soccer.published import published_view

    # Notifications only ever concern published matches (2026-11-03): unpublishing makes an
    # item "gone", which the planner already tells a person about once.
    # The published snapshot, not the working values: a plain save changes nothing here, so no
    # notice; publishing the changes does (2026-11-04).
    matches = published_view(
        Match.objects.published()
        .filter(stage__league__tournament=tournament, is_bye=False)
        .select_related("field", "home_team", "away_team")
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
                    title=f"Soccer match against {display_opponent(name, known)}",
                    start=match.scheduled_start,
                    fp={
                        "start": _iso(match.scheduled_start),
                        "field": match.field.name if match.field else "",
                        "opponent": name,
                        "opponent_known": known,
                        "status": match.status,
                    },
                    finished=match.status in match.REPORTED_STATUSES,
                    cancelled=match.status == match.Status.CANCELLED,
                    kind="match",
                )
            )
    return items


@provider
def soccer_referee_items(tournament) -> list[Item]:
    from soccer.models import MatchReferee
    from soccer.published import published_view

    rows = list(
        MatchReferee.objects.filter(
            match__stage__league__tournament=tournament,
            referee__active=True,
        )
        .exclude(referee__user__isnull=True, referee__login_email="")
        .filter(match__visibility=Visibility.PUBLISHED)
        .select_related("match__field", "match__home_team", "match__away_team")
    )
    items = []
    views = {v.pk: v for v in published_view([r.match for r in rows])}
    for row in rows:
        match = views[row.match_id]
        home = match.home_team.name if match.home_team else match.home_placeholder or "TBD"
        away = match.away_team.name if match.away_team else match.away_placeholder or "TBD"
        items.append(
            Item(
                key=f"soccer.assign:{match.pk}:{row.referee_id}",
                scope=("referee", row.referee_id),
                title=f"Refereeing {home} vs {away}",
                start=match.scheduled_start,
                fp={
                    "start": _iso(match.scheduled_start),
                    "field": match.field.name if match.field else "",
                    "home": home,
                    "away": away,
                    "role": row.role,
                    "status": match.status,
                },
                finished=match.status in match.REPORTED_STATUSES,
                cancelled=match.status == match.Status.CANCELLED,
                kind="shift",
            )
        )
    return items


@provider
def rescue_run_items(tournament) -> list[Item]:
    from rescue.models import RescueRun

    # Rescue keeps ``Stage.status`` (V6, 2026-11-03): its runs are still gated by it.
    runs = (
        RescueRun.objects.filter(stage__league__tournament=tournament, team__isnull=False)
        .exclude(stage__status=Stage.Status.DRAFT)
        .select_related("field", "round")
    )
    done = (RescueRun.Status.SCORED, RescueRun.Status.SIGNED, RescueRun.Status.CANCELLED)
    items = []
    for run in runs:
        items.append(
            Item(
                key=f"rescue.run:{run.pk}",
                scope=("team", run.team_id),
                title="Rescue run" + (f", {run.round.name}" if run.round else ""),
                start=run.start_time,
                fp={
                    "start": _iso(run.start_time),
                    "field": run.field.name,
                    "round": run.round.name if run.round else "",
                    "status": run.status,
                },
                finished=run.status in done and run.status != RescueRun.Status.CANCELLED,
                cancelled=run.status == RescueRun.Status.CANCELLED,
                kind="match",
            )
        )
    return items


def all_items(tournament) -> list[Item]:
    items: list[Item] = []
    for fn in PROVIDERS:
        items.extend(fn(tournament))
    return items
