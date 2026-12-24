"""The visibility matrix (decision #24): every kind of thing against every output, asserted
on the real readers. ``docs/visibility-matrix.md`` holds the same table, kept in step by hand."""

import datetime as dt

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.fields.locations import room
from core.ical import blocks as ical_blocks
from core.ical import team as ical_team
from core.ical import team_events as ical_team_events
from core.ical.export import ExportRequest
from core.models import TeamEvent
from core.notifications.items import soccer_team_items
from core.team_events.display import public_events
from core.team_events.notify import team_event_items
from core.teams.schedule import team_schedule
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
    make_event_block,
)
from soccer.calendar import ical as soccer_ical
from soccer.models import ScheduleTemplate
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory, report_match
from soccer.views.display import upcoming_matches
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

START = dt.datetime(2030, 3, 14, 10, tzinfo=dt.UTC)
COLUMNS = (
    "public schedule",
    "team portal",
    "staff pages",
    "notifications",
    "team iCal",
    "referee iCal",
    "public pages",
)

# (row label in the doc) -> one value per column, in COLUMNS order.
MATRIX = {
    "Match, published": ("yes", "yes", "yes", "yes", "yes", "yes", "yes"),
    "Match, internal": ("no", "no", "yes", "no", "no", "no", "no"),
    # "published": the values as published; "working": the values staff are editing.
    "Match, published, with changes not published": (
        "published",
        "published",
        "working",
        "published",
        "published",
        "published",
        "published",
    ),
    "Placeholder slot, shown (published match)": ("named",) * 7,
    "Placeholder slot, hidden (published match)": (
        "generic",
        "generic",
        "named",
        "generic",
        "generic",
        "generic",
        "generic",
    ),
    "Team event, published": ("yes",) * 7,
    "Team event, internal": ("no", "no", "yes", "no", "no", "no", "no"),
    "Event block, information, public": ("n/a", "n/a", "yes", "n/a", "yes", "no", "n/a"),
    "Event block, information, staff only": ("n/a", "n/a", "yes", "n/a", "no", "no", "n/a"),
    "Standings and results (of an internal match)": (
        "n/a",
        "n/a",
        "yes",
        "n/a",
        "n/a",
        "n/a",
        "yes",
    ),
}


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(public_tournament):
    ScheduleTemplate.objects.get_or_create(
        tournament=public_tournament, defaults={"default_match_duration": dt.timedelta(minutes=20)}
    )
    league = LeagueFactory(tournament=public_tournament, abbrev="SO", name="Soccer")
    stage = StageFactory(league=league, name="Finals")
    mine = TeamFactory(league=league, name="Mine")
    rival = TeamFactory(league=league, name="Rival")
    referee = RefereeFactory(tournament=public_tournament, person__user=UserFactory())
    return {
        "t": public_tournament,
        "league": league,
        "stage": stage,
        "mine": mine,
        "rival": rival,
        "referee": referee,
    }


def _match(w, *, visibility, placeholder=False, hide=False):
    kwargs = {"home_team": w["mine"], "away_team": w["rival"]}
    if placeholder:
        kwargs = {
            "home_team": w["mine"],
            "away_team": None,
            "away_placeholder": "Winner of SO#0:SF1",
        }
    row = MatchFactory(
        stage=w["stage"],
        scheduled_start=START,
        visibility=visibility,
        hide_placeholders=hide,
        **kwargs,
    )
    MatchRefereeFactory(match=row, referee=w["referee"])
    return row


def _event(w, *, visibility):
    row = TeamEvent.objects.create(
        tournament=w["t"],
        name="Jury slot",
        starts_at=START,
        ends_at=START + dt.timedelta(minutes=15),
        # Published and ticked Public (lane C2's publish state); internal is a draft.
        published_at=timezone.now() if visibility == "published" else None,
        public=visibility == "published",
    )
    row.fields.add(room(w["t"], "Room B"))
    row.teams.add(w["mine"])
    row.staff_referees.add(w["referee"])
    return row


def _block(w, *, public):
    return make_event_block(
        tournament=w["t"],
        name="Welcome note",
        kind="info",
        date=START.date(),
        starts_at=dt.time(9),
        ends_at=dt.time(9, 30),
        public=public,
    )


def _build(w, row):
    if row.startswith("Match, published, with changes not published"):
        match = _match(w, visibility="published")
        # The working copy moves to a new opponent; the published snapshot stays with "Rival".
        publishing.set_visibility(w["t"], [match.pk], publishing.PUBLISH)
        match.refresh_from_db()
        match.away_team = TeamFactory(league=w["league"], name="Newcomer")
        match.save()
        return "match", match
    if row.startswith("Match, "):
        return "match", _match(w, visibility=row.split(", ")[1])
    if row.startswith("Placeholder slot, shown"):
        return "match", _match(w, visibility="published", placeholder=True)
    if row.startswith("Placeholder slot, hidden"):
        return "match", _match(w, visibility="published", placeholder=True, hide=True)
    if row.startswith("Team event"):
        return "event", _event(w, visibility=row.split(", ")[1])
    if row.startswith("Event block"):
        return "block", _block(w, public="staff only" not in row)
    for team in (w["mine"], w["rival"]):
        StageEntryFactory(stage=w["stage"], team=team)
    match = _match(w, visibility="internal")
    report_match(match, 3, 1)
    return "standings", match


def _verdict(kind, texts, *, named=None, changed=False):
    """``yes``/``no``, ``named``/``generic`` for a placeholder slot, ``published``/``working``
    for a match with unpublished changes (which opponent the reader shows)."""
    joined = " | ".join(texts)
    if changed:
        if "Newcomer" in joined:
            return "working"
        return "published" if "Rival" in joined else "no"
    if named is None:
        return "yes" if texts else "no"
    if not texts:
        return "no"
    if "Winner SF1" in joined:
        return "named"
    return "generic" if "to be decided" in joined.lower() else "no"


def _titles_schedule(w, public):
    rows = team_schedule(w["mine"], public=public)
    return [r.title for part in rows.values() for r in part]


def _ical_texts(w, request_kind):
    request = ExportRequest(
        tournament=w["t"],
        scope=request_kind,
        team=w["mine"] if request_kind == "team" else None,
        referee=w["referee"] if request_kind == "referee" else None,
        leagues=[w["league"]],
    )
    if request_kind == "team":
        items = [
            *ical_team.export_items(request),
            *ical_team_events.export_items(request),
            *ical_blocks.export_items(request),
        ]
    else:
        items = [*soccer_ical.export_items(request), *ical_team_events.export_items(request)]
    return [i.summary for i in items]


def _staff_texts(w, kind, obj):
    client = Client()
    client.force_login(make_caller("host", w["t"]))
    slug, abbrev = w["t"].slug, w["league"].abbrev
    if kind == "match":
        page = client.get(
            reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": abbrev})
        )
        return [f"{m.home_label} v {m.away_label}" for m in page.context["upcoming_matches"]]
    if kind == "event":
        html = client.get(
            reverse("tournament:calendar", kwargs={"slug": slug}) + "?view=list"
        ).content.decode()
        return [obj.name] if obj.name in html else []
    if kind == "block":
        html = client.get(
            reverse("tournament:calendar", kwargs={"slug": slug}) + "?view=list"
        ).content.decode()
        return [obj.name] if obj.name in html else []
    page = client.get(
        reverse(
            "soccer:stage_standings", kwargs={"slug": slug, "abbrev": abbrev, "pk": w["stage"].pk}
        )
    )
    return ["Mine"] if "Mine" in page.content.decode() else []


def _public_texts(w, kind, obj):
    client = Client()
    slug, abbrev = w["t"].slug, w["league"].abbrev
    if kind == "match":
        page = client.get(
            reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": abbrev})
        )
        shown = [
            f"{m.public_home_label} v {m.public_away_label}"
            for m in page.context["upcoming_matches"]
        ]
        on_screen = [
            f"{m.public_home_label} v {m.public_away_label}" for m in upcoming_matches(w["t"])
        ]
        return shown if shown == on_screen else shown + on_screen
    if kind == "event":
        return [e.name for e in public_events(w["t"])]
    if kind == "standings":
        # The public reads standings on the league's full standings page (no stage page).
        page = client.get(
            reverse("soccer:league_standings", kwargs={"slug": slug, "abbrev": abbrev})
        )
        return ["Mine"] if page.status_code == 200 and "Mine" in page.content.decode() else []
    return None  # event blocks: no public page lists them


def probe(w, row, built, column):
    kind, obj = built
    placeholder = "Placeholder slot" in row
    named = True if placeholder else None
    applies = {
        "match": set(COLUMNS),
        "event": set(COLUMNS),
        "block": {"staff pages", "team iCal", "referee iCal"},
        "standings": {"staff pages", "public pages"},
    }[kind]
    if column not in applies:
        return "n/a"
    if kind == "event" and column == "notifications":
        texts = [str(i.title) for i in team_event_items(w["t"])]
    elif column == "public schedule" or column == "team portal":
        texts = _titles_schedule(w, column == "public schedule")
        if kind == "event":
            texts = [t for t in texts if t == obj.name]
        else:
            texts = [t for t in texts if t.startswith("Soccer vs")]
    elif column == "notifications":
        texts = [
            str(i.title) for i in soccer_team_items(w["t"]) if i.scope == ("team", w["mine"].pk)
        ]
    elif column == "team iCal":
        texts = _ical_texts(w, "team")
        texts = [
            t for t in texts if (t == obj.name if kind in ("event", "block") else "Soccer" in t)
        ]
    elif column == "referee iCal":
        texts = _ical_texts(w, "referee")
        texts = [t for t in texts if (t == obj.name if kind == "event" else "Referee" in t)]
        if kind == "block":
            texts = [t for t in _ical_texts(w, "referee") if t == obj.name]
    elif column == "staff pages":
        texts = _staff_texts(w, kind, obj)
    else:
        texts = _public_texts(w, kind, obj) or []
    return _verdict(kind, texts, named=named, changed="changes not published" in row)


# The default run probes one row per reader path (published/internal match, unpublished changes, a
# hidden placeholder, an internal team event, a staff-only block); the other rows run in the sweeps.
_DEFAULT_ROWS = {
    "Match, published, with changes not published",
    "Match, internal",
    "Placeholder slot, hidden (published match)",
    "Team event, internal",
    "Event block, information, staff only",
}


@pytest.mark.parametrize(
    "row",
    [row if row in _DEFAULT_ROWS else pytest.param(row, marks=pytest.mark.sweep) for row in MATRIX],
)
def test_the_matrix_holds_on_the_real_readers(world, row):
    """One build per row, every column probed on it; the "n/a" cells have no reader. A row costs
    1-2 s (staff and public pages are fetched): the rows of the same reader path are sweeps."""
    built = _build(world, row)
    got = {column: probe(world, row, built, column) for column in COLUMNS}
    assert got == dict(zip(COLUMNS, MATRIX[row], strict=True))
