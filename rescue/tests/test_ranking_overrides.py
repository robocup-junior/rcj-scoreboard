"""Organizer overrides of Rescue places (RNK-021): the Overall ranking and a run stage's ranking,
set on the Ranking page with a reason, audit-logged, marked "overridden" and reset to computed.
For the staff only: the public standings keep the computed places."""

import re

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import PlaceOverride
from core.roles import Cap
from core.standings_pdf.tables import standings_tables
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.models import RescueOverallOverride, RescueRun
from rescue.place_overrides import apply
from rescue.ranking import compute_ranking
from rescue.ranking_overall import OverallRow, compute_overall
from rescue.tests.factories import RescueRunFactory
from rescue.views.tournament_export import tables

pytestmark = pytest.mark.django_db

REASON = "Jury decision after a protest"


@pytest.fixture
def world(public_tournament):
    """A Line league with one run stage; Alpha scored 100, Bravo 50."""
    league = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(
        league=league, name="Main", league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    alpha, bravo = (
        TeamFactory(league=league, name="Alpha"),
        TeamFactory(league=league, name="Bravo"),
    )
    for team, score in ((alpha, 100), (bravo, 50)):
        RescueRunFactory(stage=stage, team=team, score=score, status=RescueRun.Status.SCORED)
    return {"tournament": public_tournament, "league": league, "stage": stage, "bravo": bravo}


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


def test_the_overall_place_is_set_shown_with_the_mark_and_reset(client_for, world):
    committee = client_for("rescue.committee")
    html = _set(committee, world, "overall").content.decode()
    override = RescueOverallOverride.objects.get()
    assert (override.team, override.place, override.reason) == (world["bravo"], 1, REASON)
    assert "data-overridden" in html and "Computed 2" in html and REASON in html
    assert _bravo_first(html)
    # The computed ranking is untouched.
    assert [r.team.name for r in compute_overall(world["league"]).rows] == ["Alpha", "Bravo"]

    html = _post(
        committee, world, "overall", action="reset_place", team=world["bravo"].pk
    ).content.decode()
    assert not RescueOverallOverride.objects.exists()
    assert "data-overridden" not in html and not _bravo_first(html)


def test_set_and_reset_are_audit_logged_with_the_reason(client_for, world):
    committee = client_for("rescue.committee")
    _set(committee, world, "overall")
    assert any("Bravo" in note and REASON in note for note in _audit_notes())
    _post(committee, world, "overall", action="reset_place", team=world["bravo"].pk)
    assert any("reset Bravo Overall place to computed" in note for note in _audit_notes())

    _set(committee, world, "runs", stage=world["stage"].pk, reason="Timing error")
    assert any("Bravo" in note and "Timing error" in note for note in _audit_notes())
    _post(
        committee,
        world,
        "runs",
        action="reset_place",
        team=world["bravo"].pk,
        stage=world["stage"].pk,
    )
    assert any("reset Bravo to computed" in note for note in _audit_notes())


@pytest.mark.parametrize("tab", ["overall", "runs"])
def test_a_reason_and_a_place_from_1_are_required(client_for, world, tab):
    committee = client_for("rescue.committee")
    extra = {"stage": world["stage"].pk} if tab == "runs" else {}
    assert "Say why" in _set(committee, world, tab, reason="  ", **extra).content.decode()
    assert "from 1 up" in _set(committee, world, tab, place=0, **extra).content.decode()
    assert "from 1 up" in _set(committee, world, tab, place="x", **extra).content.decode()
    assert not RescueOverallOverride.objects.exists() and not PlaceOverride.objects.exists()


@pytest.mark.parametrize("team", ["of another league", "²"])  # "²".isdigit() but not an int
def test_a_team_of_another_league_or_no_team_is_refused(client_for, world, team):
    if team == "of another league":
        league = LeagueFactory(tournament=world["tournament"], league_type="rescue")
        team = TeamFactory(league=league).pk
    html = _set(client_for("rescue.committee"), world, "overall", team=team).content.decode()
    assert "Choose a team of this league" in html
    assert not RescueOverallOverride.objects.exists()


def test_the_public_and_the_all_standings_pdf_keep_the_computed_overall_place(
    client, client_for, world
):
    committee = client_for("rescue.committee")
    _set(committee, world, "overall")
    _post(committee, world, "overall", action="publish_overall")
    html = _public(client, world)
    assert "data-overridden" not in html and REASON not in html
    assert not _bravo_first(html)
    world["league"].refresh_from_db()
    overall = standings_tables(world["league"], None, frozenset(Cap))[0]
    assert [row[:2] for row in overall.rows] == [["1", "Alpha"], ["2", "Bravo"]]


def test_the_tournament_zip_standings_show_the_places_set_by_hand(client_for, world):
    committee = client_for("rescue.committee")
    _set(committee, world, "overall")
    _set(committee, world, "runs", stage=world["stage"].pk)
    for _stage, ((_title, _head, rows),) in tables(world["league"]):
        assert [(r[0], r[1], r[-1]) for r in rows] == [
            (1, "Bravo", "Organizer override"),
            (1, "Alpha", ""),
        ]


def test_the_staff_pdf_exports_show_the_places_set_by_hand(client_for, world):
    committee = client_for("rescue.committee")
    _set(committee, world, "overall")
    _set(committee, world, "runs", stage=world["stage"].pk)
    caps = frozenset(Cap)
    (overall,) = standings_tables(world["league"], None, caps, overall=True)
    (stage,) = standings_tables(world["league"], world["stage"], caps)
    for table in (overall, stage):
        assert [row[:2] for row in table.rows] == [
            ["1 (overridden, computed 2)", "Bravo"],
            ["1", "Alpha"],
        ]
        assert REASON not in str(table)


def test_the_stage_place_is_set_on_the_runs_tab_and_shown_on_the_stage_ranking(client_for, world):
    committee = client_for("rescue.committee")
    stage = world["stage"]
    html = _set(committee, world, "runs", stage=stage.pk).content.decode()
    override = PlaceOverride.objects.get()
    assert (override.stage, override.team, override.place) == (stage, world["bravo"], 1)
    assert "data-overridden" in html and "Computed 2" in html and REASON in html
    assert _bravo_first(html)

    page = _stage_page(committee, world)
    assert "data-overridden" in page and "computed 2" in page and REASON in page
    assert _bravo_first(page)
    assert "(overridden, computed 2)" in _stage_page(committee, world, "rescue:stage_ranking_print")
    # Neither the stage's computed ranking nor the Overall moves.
    assert [r.team.name for r in compute_ranking(stage)[0]] == ["Alpha", "Bravo"]
    assert not RescueOverallOverride.objects.exists()
    assert [r.team.name for r in compute_overall(world["league"]).rows] == ["Alpha", "Bravo"]

    _post(committee, world, "runs", action="reset_place", team=world["bravo"].pk, stage=stage.pk)
    assert not PlaceOverride.objects.exists()
    assert "data-overridden" not in _stage_page(committee, world)


def test_a_stage_of_another_league_is_refused(client_for, world):
    other = StageFactory(
        league=LeagueFactory(tournament=world["tournament"], league_type="rescue"),
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    response = _set(client_for("rescue.committee"), world, "runs", stage=other.pk)
    assert response.status_code == 404
    assert not PlaceOverride.objects.exists()


@pytest.mark.parametrize("tab", ["overall", "runs"])
def test_only_the_committee_and_the_host_override(client_for, world, tab):
    extra = {"stage": world["stage"].pk} if tab == "runs" else {}
    assert _set(client_for("rescue.judge"), world, tab, **extra).status_code == 403
    assert not RescueOverallOverride.objects.exists() and not PlaceOverride.objects.exists()
    assert _set(client_for("host"), world, tab, **extra).status_code == 200
    assert RescueOverallOverride.objects.exists() or PlaceOverride.objects.exists()


def test_an_archived_tournament_refuses_overrides(client_for, world):
    committee = client_for("rescue.committee")
    tournament = world["tournament"]
    tournament.is_archived, tournament.archived_at = True, timezone.now()
    tournament.save()
    assert _set(committee, world, "overall").status_code == 423
    assert _set(committee, world, "runs", stage=world["stage"].pk).status_code == 423
    assert not RescueOverallOverride.objects.exists() and not PlaceOverride.objects.exists()


def _bravo_token(client, world, tab):
    html = client.get(_url(world, tab)).content.decode()
    pattern = rf'name="team" value="{world["bravo"].pk}">\s*<input type="hidden" name="token" value="([^"]+)"'
    return re.search(pattern, html).group(1)


def _shown_place(world, tab):
    if tab == "runs":
        return PlaceOverride.objects.get(team=world["bravo"]).place
    return RescueOverallOverride.objects.get(team=world["bravo"]).place


@pytest.mark.parametrize("tab", ["overall", "runs"])
@pytest.mark.parametrize("action", ["set_place", "reset_place"])
def test_an_override_from_a_page_opened_before_another_save_is_refused(
    client_for, world, tab, action
):
    committee = client_for("rescue.committee")
    extra = {"stage": world["stage"].pk} if tab == "runs" else {}
    _set(committee, world, tab, **extra)
    opened = _bravo_token(committee, world, tab)
    _set(committee, world, tab, place=2, reason="Second protest", **extra)

    stale = {"team": world["bravo"].pk, "place": 1, "reason": REASON, "token": opened, **extra}
    response = _post(committee, world, tab, action=action, **stale)

    assert response.status_code == 409
    assert _shown_place(world, tab) == 2
    fresh = {**stale, "token": _bravo_token(committee, world, tab)}
    assert _post(committee, world, tab, action="set_place", **fresh).status_code == 200
    assert _shown_place(world, tab) == 1


def test_a_place_set_by_hand_goes_before_a_computed_one_and_places_an_unranked_team():
    first, second, unranked = (OverallRow(team=TeamFactory.build(pk=pk)) for pk in (1, 2, 3))
    first.rank, second.rank = 1, 2
    rows = apply([first, second, unranked], {3: (1, "late document")})
    assert rows == [unranked, first, second]
    assert (unranked.rank, unranked.computed_place, unranked.override_reason) == (
        1,
        None,
        "late document",
    )
    assert first.overridden is False and unranked.overridden is True
