"""Organizer overrides of Rescue places (RNK-021): the Overall ranking and a run stage's ranking,
set on the Ranking page with a reason, audit-logged, marked "overridden" and reset to computed.
For the staff only: the public standings keep the computed places."""

import re

import pytest
from auditlog.models import LogEntry
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import PlaceOverride
from core.roles import Cap
from core.standings_pdf.views import standings_tables
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.models import RescueOverallOverride, RescueRun
from rescue.place_overrides import OverallPlaces
from rescue.ranking import compute_ranking
from rescue.ranking_overall import OverallRow, compute_overall
from rescue.tests.factories import RescueRunFactory
from rescue.views.tournament_export import tables
from tests.helpers import make_caller
from tests.world import module_world

pytestmark = pytest.mark.django_db

REASON = "Jury decision after a protest"


def build_world():
    """A Line league with one run stage; Alpha scored 100, Bravo 50."""
    tournament = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(
        league=league, name="Main", league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    alpha, bravo = (
        TeamFactory(league=league, name="Alpha"),
        TeamFactory(league=league, name="Bravo"),
    )
    for team, score in ((alpha, 100), (bravo, 50)):
        RescueRunFactory(stage=stage, team=team, score=score, status=RescueRun.Status.SCORED)
    return {"tournament": tournament, "league": league, "stage": stage, "bravo": bravo}


world = module_world(build_world)


def _as(role, world):
    """A client signed in as ``role`` on the world's tournament."""
    client = Client()
    client.force_login(make_caller(role, world["tournament"]))
    return client


def _url(world, tab):
    return reverse(f"rescue:ranking_{tab}", kwargs={"slug": world["tournament"].slug})


def _post(client, world, tab, **data):
    return client.post(_url(world, tab), {"league": world["league"].pk, **data}, follow=True)


def _set(client, world, tab, place=1, reason=REASON, **data):
    data = {"team": world["bravo"].pk, "place": place, "reason": reason, **data}
    return _post(client, world, tab, action="set_place", **data)


def _bravo_first(html):
    """Bravo's row comes before Alpha's in the page's (first) ranking table."""
    body = html[html.index("<tbody") :]
    return body.index("Bravo") < body.index("Alpha")


def _stage_page(client, world, name="rescue:stage_ranking"):
    kw = {
        "slug": world["tournament"].slug,
        "abbrev": world["league"].abbrev,
        "pk": world["stage"].pk,
    }
    return client.get(reverse(name, kwargs=kw)).content.decode()


def _public(client, world):
    kw = {"slug": world["tournament"].slug, "abbrev": world["league"].abbrev}
    return client.get(reverse("soccer:league_standings", kwargs=kw)).content.decode()


def _audit_notes():
    return [
        e.additional_data.get("override", "") for e in LogEntry.objects.all() if e.additional_data
    ]


def _tokened(client, world, tab, **extra):
    """Bravo's place is set ("Second protest": 2) after the page was opened; the stale form posted."""
    opened = _bravo_token(client, world, tab)
    _set(client, world, tab, place=2, reason="Second protest", **extra)
    return {"team": world["bravo"].pk, "place": 1, "reason": REASON, "token": opened, **extra}


def _bravo_token(client, world, tab):
    html = client.get(_url(world, tab)).content.decode()
    pattern = rf'name="team" value="{world["bravo"].pk}">\s*<input type="hidden" name="token" value="([^"]+)"'
    return re.search(pattern, html).group(1)


def _shown_place(world, tab):
    if tab == "runs":
        return PlaceOverride.objects.get(team=world["bravo"]).place
    return RescueOverallOverride.objects.get(team=world["bravo"]).place


def _refused_inputs(committee, world, tab, **extra):
    assert "Say why" in _set(committee, world, tab, reason="  ", **extra).content.decode()
    assert "from 1 up" in _set(committee, world, tab, place=0, **extra).content.decode()
    assert "from 1 up" in _set(committee, world, tab, place="x", **extra).content.decode()
    assert not RescueOverallOverride.objects.exists() and not PlaceOverride.objects.exists()


def test_the_overall_place_is_set_shown_with_the_mark_audited_and_reset(world):
    committee = _as("rescue.committee", world)
    _refused_inputs(committee, world, "overall")
    other = TeamFactory(league=LeagueFactory(tournament=world["tournament"], league_type="rescue"))
    for team in (other.pk, "²"):  # of another league; "²".isdigit() but is not an int
        html = _set(committee, world, "overall", team=team).content.decode()
        assert "Choose a team of this league" in html, team
    assert not RescueOverallOverride.objects.exists()

    html = _set(committee, world, "overall").content.decode()
    override = RescueOverallOverride.objects.get()
    assert (override.team, override.place, override.reason) == (world["bravo"], 1, REASON)
    assert "data-overridden" in html and "Computed 2" in html and REASON in html
    assert _bravo_first(html)
    # The computed ranking is untouched.
    assert [r.team.name for r in compute_overall(world["league"]).rows] == ["Alpha", "Bravo"]
    assert any("Bravo" in note and REASON in note for note in _audit_notes())

    # A page opened before another save is refused; the fresh token goes through.
    stale = _tokened(committee, world, "overall")
    assert _post(committee, world, "overall", action="set_place", **stale).status_code == 409
    assert _shown_place(world, "overall") == 2
    fresh = {**stale, "token": _bravo_token(committee, world, "overall")}
    assert _post(committee, world, "overall", action="set_place", **fresh).status_code == 200
    assert _shown_place(world, "overall") == 1

    html = _post(
        committee, world, "overall", action="reset_place", team=world["bravo"].pk
    ).content.decode()
    assert not RescueOverallOverride.objects.exists()
    assert "data-overridden" not in html and not _bravo_first(html)
    assert any("reset Bravo Overall place to computed" in note for note in _audit_notes())


def test_the_stage_place_is_set_on_the_runs_tab_audited_and_shown_on_the_stage_ranking(world):
    committee = _as("rescue.committee", world)
    stage = world["stage"]
    _refused_inputs(committee, world, "runs", stage=stage.pk)
    other = StageFactory(
        league=LeagueFactory(tournament=world["tournament"], league_type="rescue"),
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    assert _set(committee, world, "runs", stage=other.pk).status_code == 404  # another league's
    assert not PlaceOverride.objects.exists()

    html = _set(committee, world, "runs", stage=stage.pk, reason="Timing error").content.decode()
    override = PlaceOverride.objects.get()
    assert (override.stage, override.team, override.place) == (stage, world["bravo"], 1)
    assert "data-overridden" in html and "Computed 2" in html and "Timing error" in html
    assert _bravo_first(html)
    assert any("Bravo" in note and "Timing error" in note for note in _audit_notes())

    page = _stage_page(committee, world)
    assert "data-overridden" in page and "computed 2" in page and "Timing error" in page
    assert _bravo_first(page)
    assert "(overridden, computed 2)" in _stage_page(committee, world, "rescue:stage_ranking_print")
    # Neither the stage's computed ranking nor the Overall moves.
    assert [r.team.name for r in compute_ranking(stage).rows] == ["Alpha", "Bravo"]
    assert not RescueOverallOverride.objects.exists()
    assert [r.team.name for r in compute_overall(world["league"]).rows] == ["Alpha", "Bravo"]

    # A page opened before another save is refused on reset too.
    stale = _tokened(committee, world, "runs", stage=stage.pk)
    assert _post(committee, world, "runs", action="reset_place", **stale).status_code == 409
    assert _shown_place(world, "runs") == 2

    _post(committee, world, "runs", action="reset_place", team=world["bravo"].pk, stage=stage.pk)
    assert not PlaceOverride.objects.exists()
    assert "data-overridden" not in _stage_page(committee, world)
    assert any("reset Bravo to computed" in note for note in _audit_notes())


def test_the_exports_show_the_places_set_by_hand_and_the_public_standings_do_not(world):
    committee = _as("rescue.committee", world)
    _set(committee, world, "overall")
    _set(committee, world, "runs", stage=world["stage"].pk)
    for _stage, ((_title, _head, rows),) in tables(world["league"]):  # the tournament zip
        assert [(r[0], r[1], r[-1]) for r in rows] == [
            (1, "Bravo", "Organizer override"),
            (1, "Alpha", ""),
        ]
    caps = frozenset(Cap)  # the staff PDFs
    (overall,) = standings_tables(world["league"], None, caps, overall=True)
    (stage,) = standings_tables(world["league"], world["stage"], caps)
    for table in (overall, stage):
        assert [row[:2] for row in table.rows] == [
            ["1 (overridden, computed 2)", "Bravo"],
            ["1", "Alpha"],
        ]
        assert REASON not in str(table)

    _post(committee, world, "overall", action="publish_overall")
    html = _public(Client(), world)
    assert "data-overridden" not in html and REASON not in html
    assert not _bravo_first(html)
    world["league"].refresh_from_db()
    public = standings_tables(world["league"], None, frozenset(Cap))[0]  # the all-standings PDF
    assert [row[:2] for row in public.rows] == [["1", "Alpha"], ["2", "Bravo"]]


@pytest.mark.sweep
def test_only_the_committee_and_the_host_override_and_an_archived_tournament_refuses(world):
    stage = {"stage": world["stage"].pk}
    judge, host = _as("rescue.judge", world), _as("host", world)
    for tab, extra in (("overall", {}), ("runs", stage)):
        assert _set(judge, world, tab, **extra).status_code == 403, tab
    assert not RescueOverallOverride.objects.exists() and not PlaceOverride.objects.exists()
    for tab, extra in (("overall", {}), ("runs", stage)):
        assert _set(host, world, tab, **extra).status_code == 200, tab
    assert RescueOverallOverride.objects.exists() and PlaceOverride.objects.exists()

    RescueOverallOverride.objects.all().delete(), PlaceOverride.objects.all().delete()
    tournament = world["tournament"]
    tournament.is_archived, tournament.archived_at = True, timezone.now()
    tournament.save()
    committee = _as("rescue.committee", world)
    assert _set(committee, world, "overall").status_code == 423
    assert _set(committee, world, "runs", **stage).status_code == 423
    assert not RescueOverallOverride.objects.exists() and not PlaceOverride.objects.exists()


def test_a_place_set_by_hand_goes_before_a_computed_one_and_places_an_unranked_team():
    first, second, unranked = (OverallRow(team=TeamFactory()) for _ in range(3))
    first.rank, second.rank = 1, 2
    places = OverallPlaces(unranked.team.league)
    places.set(unranked.team, 1, "late document", None)
    rows = [first, second, unranked]
    places.apply(rows)
    assert rows == [unranked, first, second]
    assert (unranked.rank, unranked.computed_place, unranked.override_reason) == (
        1,
        None,
        "late document",
    )
    assert first.overridden is False and unranked.overridden is True
