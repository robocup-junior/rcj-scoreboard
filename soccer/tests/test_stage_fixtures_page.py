"""The stage fixtures page (``tournament:entry_list``): step cards, the Teams list, Generate with
hand edits, the Auto-place button, the embedded calendar (other stages faded) and the checks
before Continue."""

import datetime
import re

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TeamFactory
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.stages import fixtures_page as stage_fixtures_page
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.tests.scheduling_helpers import at, open_field, slot_25
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

MIN25 = datetime.timedelta(minutes=25)


def _kw(stage):
    return {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}


def page_url(stage):
    return reverse("tournament:entry_list", kwargs=_kw(stage))


def checks_url(stage):
    return reverse("tournament:stage_continue_checks", kwargs=_kw(stage))


@pytest.fixture
def rr(stage):
    """A round-robin stage with four teams entered, nothing generated."""
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    teams = [TeamFactory(league=stage.league, name=f"Team {n}") for n in "ABCD"]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    stage.teams = teams
    return stage


def get(client, stage, **params):
    r = client.get(page_url(stage), params)
    assert r.status_code == 200
    return r, r.content.decode()


def generate(client, response):
    """Post the Generate form as the page renders it (hidden fields and all)."""
    form = re.search(
        r'<form method="post" action="([^"]+)" id="fx-generate".*?</form>', response, re.S
    )
    assert form, "no Generate form"
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form.group(0)))
    multi = re.findall(r'<input type="hidden" name="(bench|bring)" value="([^"]*)"', form.group(0))
    data = {k: v for k, v in fields.items() if k not in ("csrfmiddlewaretoken", "bench", "bring")}
    for name in ("bench", "bring"):
        data[name] = [v for k, v in multi if k == name]
    return client.post(form.group(1), data)


# --- the layout ----------------------------------------------------------------------------------


def test_the_stage_page_is_still_at_the_old_url_and_the_old_tables_follow(host_client, rr):
    r, body = get(host_client, rr)
    assert (
        r.request["PATH_INFO"]
        == f"/t/{rr.league.tournament.slug}/leagues/IR/stages/{rr.pk}/entries/"
    )
    # The groups-and-seeds form, "Add team" and the source button stay (in a collapsed part).
    assert (
        'id="fx-groups"' in body
        and 'form="bulk-form" class="btn">Save<' in body
        and "Add team" in body
    )


# --- Teams ---------------------------------------------------------------------------------------


def test_all_teams_are_in_by_default_in_a_searchable_pick_list(host_client, rr):
    _r, body = get(host_client, rr)
    assert "data-picklist" in body.split('id="fx-teams"')[1]
    box = body.split('id="fx-team-list"')[1].split("</section>")[0]
    for team in rr.teams:
        assert team.name in box
    assert box.count("checked") >= 4 and "disabled" not in box.split("</div>\n        </div>")[0]
    assert "4 teams in" in body


def test_a_team_of_the_league_that_is_not_in_the_stage_is_listed_unticked(host_client, rr):
    outsider = TeamFactory(league=rr.league, name="Outside Team")
    _r, body = get(host_client, rr)
    row = re.search(
        rf'<div class="fx2-team"[^>]*data-team="{outsider.pk}".*?</div>', body, re.S
    ).group(0)
    assert 'data-state="outside"' in row and "checked" not in row and "not in this stage" in row


def _withdraw_url(stage, team):
    entry = stage.entries.get(team=team)
    return reverse("tournament:entry_withdraw", kwargs={**_kw(stage), "eid": entry.pk})


def test_withdraw_opens_the_stage_withdrawal_pop_up_not_the_team_page(host_client, rr):
    _r, body = get(host_client, rr)
    team = rr.teams[0]
    withdraw = _withdraw_url(rr, team)
    # The Teams box and the Groups and seeds table both open the stage's confirmation pop-up.
    assert f'<a class="fx2-link" href="{withdraw}" data-withdraw-popup>Withdraw&hellip;</a>' in body
    groups = body.split('id="fx-groups"')[1]
    assert f'href="{withdraw}" data-withdraw-popup>Withdraw&hellip;</a>' in groups
    team_page = reverse(
        "tournament:team_edit",
        kwargs={"slug": rr.league.tournament.slug, "abbrev": rr.league.abbrev, "pk": team.pk},
    )
    assert not re.search(rf'href="{re.escape(team_page)}"[^>]*>Withdraw', body)
    assert "Opens the team page" not in body
    assert "Withdraw</button>" not in body


def test_the_withdraw_pop_up_asks_first_and_its_withdraw_button_withdraws(host_client, rr):
    _r, body = get(host_client, rr)
    generate(host_client, body)
    _r, body = get(host_client, rr)
    team = rr.teams[0]
    withdraw = _withdraw_url(rr, team)
    assert f'href="{withdraw}" data-withdraw-popup' in body
    # The pop-up's question: the confirmation page's, with the team's three open matches.
    question = host_client.get(withdraw, headers={"X-Requested-With": "fetch"}).json()
    assert question["title"] == f"Withdraw {team.name} from {rr.name}?"
    assert question["action"] == f"Yes, withdraw {team.name}"
    assert f"{team.name} has 3 open matches:" in question["body"]
    assert len(question["lines"]) == 3 and all(team.name in line for line in question["lines"])
    entry = rr.entries.get(team=team)
    assert entry.status == "active"  # asking changes nothing
    # Its Withdraw posts to the same URL, which withdraws and comes back to the Fixtures page.
    resp = host_client.post(withdraw)
    assert resp.status_code == 302 and resp.url == page_url(rr)
    entry.refresh_from_db()
    assert entry.status == "withdrawn"
    _r, after = get(host_client, rr)
    assert withdraw not in after


def test_leaving_a_team_out_shows_it_unticked_and_carries_the_edit_to_generate(host_client, rr):
    out = rr.teams[3]
    r, body = get(host_client, rr, bench=out.pk)
    row = re.search(rf'<div class="fx2-team"[^>]*data-team="{out.pk}".*?</div>', body, re.S).group(
        0
    )
    assert 'data-state="benched"' in row and "checked" not in row and "left out" in row
    assert r.context["fx"].preview.proposal.match_count == 3  # three teams: three pairs
    assert f'name="bench" value="{out.pk}"' in body
    assert "3 teams in, 1 left out" in body


def test_bringing_a_team_in_from_the_league(host_client, rr):
    new = TeamFactory(league=rr.league, name="Newcomer")
    r, body = get(host_client, rr, bench=rr.teams[0].pk, bring=new.pk)
    assert r.context["fx"].preview.proposal.match_count == 6
    assert f'name="bring" value="{new.pk}"' in body and "Newcomer" in body


def test_a_swap_edit_is_posted_with_generate_and_changes_who_plays_whom(host_client, rr):
    r, _ = get(host_client, rr)
    proposal = r.context["fx"].preview.proposal
    a, b = proposal.seats[0], proposal.seats[1]
    r, body = get(host_client, rr, **{f"seat-{a.key}": b.team.pk, f"seat-{b.key}": a.team.pk})
    assert r.context["fx"].edits["seats"] == {a.key: b.team.pk, b.key: a.team.pk}
    assert f'name="seat-{a.key}" value="{b.team.pk}"' in body


# --- Generate ------------------------------------------------------------------------------------


def test_generate_button_is_on_the_fixtures_box_and_creates_the_matches(host_client, rr):
    _r, body = get(host_client, rr)
    box = body.split('id="fx-fixtures"')[1].split('id="fx-calendar"')[0]
    assert 'id="fx-generate-btn"' in box and "Generate" in box
    resp = generate(host_client, body)
    assert resp.status_code == 302 and resp.url == page_url(rr) + "#fixtures"
    assert Match.objects.filter(stage=rr).count() == 6
    _r, after = get(host_client, rr)
    assert "6 generated" in after and 'id="fx-generate-btn"' not in after
    assert after.count("data-grip") == 6  # every match can be dragged onto the calendar
    # The team list is now locked (frozen) and says who plays when.
    assert "disabled" in after.split('id="fx-team-list"')[1].split("</div>")[0]


def test_generate_with_a_team_left_out_leaves_it_out(host_client, rr):
    out = rr.teams[3]
    _r, body = get(host_client, rr, bench=out.pk)
    resp = generate(host_client, body)
    assert resp.status_code == 302
    played = set(Match.objects.filter(stage=rr).values_list("home_team", "away_team"))
    assert out.pk not in {t for pair in played for t in pair}
    assert Match.objects.filter(stage=rr).count() == 3


def test_generate_refuses_a_code_a_rescue_run_kept_after_a_league_rename(host_client, rr):
    rescue = LeagueFactory(tournament=rr.league.tournament, abbrev="RL", league_type="rescue")
    RescueRunFactory(
        stage=StageFactory(league=rescue, league_app="rescue", stage_type="line", order=1)
    )
    rescue.abbrev = "RX"  # the run keeps RL#1:01
    rescue.save()
    rr.league.abbrev = "RL"
    rr.league.save()
    rr.order = 1
    rr.save()
    _r, body = get(host_client, rr)
    resp = generate(host_client, body)
    assert resp.status_code == 200 and "RL#1:01" in resp.content.decode()
    assert not Match.objects.filter(stage=rr).exists()


def test_generate_is_disabled_with_a_reason_when_it_cannot_run(host_client, stage):
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    r, body = get(host_client, stage)
    assert 'id="fx-generate-btn" disabled' in body and 'id="generate-help"' in body
    assert reverse("tournament:stage_generate_fixtures_confirm", kwargs=_kw(stage)) not in body
    assert not r.context["fx"].can_generate


def test_a_schedule_viewer_sees_the_page_without_generate(
    schedule_viewer_for, public_tournament, rr
):
    body = schedule_viewer_for(public_tournament).get(page_url(rr)).content.decode()
    assert 'id="fx-app"' in body and "fx-generate" not in body
    assert reverse("tournament:stage_generate_fixtures_confirm", kwargs=_kw(rr)) not in body


def test_a_low_role_keeps_the_plain_page(client_for, public_tournament, rr):
    # The public gets a 404 here (core.mixins.PUBLIC_PAGES); a linked referee is the low role.
    body = client_for("referee").get(page_url(rr)).content.decode()
    assert 'id="fx-app"' not in body and "Team A" in body


# --- the calendar box ----------------------------------------------------------------------------


@pytest.fixture
def placed(rr, tournament):
    """A generated stage: its matches, one of them placed, and another stage's match."""
    slot_25(tournament)
    table = open_field(tournament, name="Table 1")
    with unlogged_writes("test data: the stage is frozen"):
        rr.entries.update(frozen_at=at(tournament, 8))
    ms = [
        MatchFactory(
            stage=rr, home_team=a, away_team=b, duration=MIN25, scheduled_start=None, field=None
        )
        for a, b in [(rr.teams[0], rr.teams[1]), (rr.teams[2], rr.teams[3])]
    ]
    ms[0].scheduled_start, ms[0].field = at(tournament, 9), table
    ms[0].save()
    # Always after ``rr``: the factory's order counts up over the whole test run, so a fixed
    # number would sit before ``rr`` in a long-lived worker.
    other = StageFactory(
        league=rr.league, name="Knockout", order=rr.order + 1, stage_type="single_elim"
    )
    foreign = MatchFactory(
        stage=other,
        home_team=rr.teams[0],
        away_team=rr.teams[2],
        duration=MIN25,
        scheduled_start=at(tournament, 10),
        field=table,
    )
    rr.ms, rr.other, rr.foreign, rr.table = ms, other, foreign, table
    return rr


def test_the_calendar_is_embedded_with_this_stage_in_front_and_the_rest_faded(host_client, placed):
    _r, body = get(host_client, placed)
    assert f'data-stage="{placed.pk}"' in body and 'class="cal2 cal2-embed"' in body
    assert f"All times in <strong>{placed.league.tournament.timezone}</strong>" in body
    assert "Calendar" in body and 'data-view-btn="list"' in body  # the Calendar | List toggle

    def row(match):
        return re.search(
            rf'<li class="([^"]*)" data-item="match:{match.pk}" data-state="(\w+)"', body
        )

    # This stage's match in front, the other one faded (the list shows the same).
    assert row(placed.ms[0]).group(2) == "show" and row(placed.foreign).group(2) == "grey"
    assert "is-grey" in row(placed.foreign).group(1)
    assert "data-row-select" in body
    # No Show by in the embed; the filters wait behind the Full calendar toggle (hidden in the slice).
    assert "Show by" not in body
    for summary in ("data-league-summary", "data-team-summary"):
        drop = re.search(rf"<details [^>]*>\s*<summary {summary}", body)
        assert drop and "data-slice-hide" in drop.group(0)
    assert 'data-slice-toggle="1"' in body and "data-slice-btn" in body


def test_auto_place_sits_on_the_calendar_box_and_returns_to_the_page(host_client, placed):
    _r, body = get(host_client, placed)
    calendar = body.split('id="fx-calendar"')[1]
    autoplace = reverse("tournament:stage_autoplace_confirm", kwargs=_kw(placed))
    assert f'id="fx-autoplace" href="{autoplace}?next=' in calendar
    assert ">Schedule automatically</a>" in calendar
    assert 'id="fx-autoplace"' not in body.split('id="fx-calendar"')[0]  # not on the fixtures box


def test_fixture_cards_carry_their_placement_and_a_selection_box(host_client, placed):
    _r, body = get(host_client, placed)
    cards = body.split("data-fixture-cards")[1]
    assert f'data-key="match:{placed.ms[0].pk}"' in cards and "Table 1" in cards
    assert cards.count("data-card-select") == 2
    assert cards.count("is-unplaced") == 1  # the unplaced match has the dashed card


def test_the_embed_dataset_has_the_unplace_endpoint(host_client, placed):
    r, _ = get(host_client, placed)
    assert r.context["fx"].calendar["data"]["urls"]["unplace"].endswith("/calendar/unplace/")


# --- Continue ------------------------------------------------------------------------------------


def test_continue_names_the_next_stage(host_client, placed):
    _r, body = get(host_client, placed)
    assert "Continue to Knockout &rarr;" in body
    fixtures = page_url(placed.other)
    assert f'id="fx-continue-btn" href="{fixtures}"' in body


def test_continue_from_the_last_stage_goes_to_the_league_page(host_client, placed):
    league = placed.other.league
    _r, body = get(host_client, placed.other)
    page = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert f"Continue to {league.name} &rarr;" in body
    assert f'id="fx-continue-btn" href="{page}"' in body


def test_continue_lists_what_is_unfinished(host_client, placed):
    # One match is unplaced, one has an empty slot.
    MatchFactory(stage=placed, home_team=placed.teams[0], away_team=None, scheduled_start=None)
    r = host_client.get(checks_url(placed))
    assert r.status_code == 200
    checks = r.json()["checks"]
    assert any("2 matches are not scheduled" in c for c in checks)
    assert any("1 fixture has an empty slot" in c for c in checks)
    assert r.json()["next"]["label"] == "Knockout"


def test_continue_lists_open_scheduling_clashes(host_client, placed, tournament):
    # Team A plays twice at once: the second match overlaps the first (same table).
    MatchFactory(
        stage=placed,
        home_team=placed.teams[0],
        away_team=placed.teams[3],
        duration=MIN25,
        scheduled_start=at(tournament, 9),
        field=placed.table,
    )
    checks = host_client.get(checks_url(placed)).json()["checks"]
    assert any("scheduling clash" in c and "still open" in c for c in checks)


def test_continue_is_quiet_when_everything_is_done(host_client, rr, tournament):
    slot_25(tournament)
    table = open_field(tournament)
    for i, (a, b) in enumerate([(rr.teams[0], rr.teams[1]), (rr.teams[2], rr.teams[3])]):
        MatchFactory(
            stage=rr,
            home_team=a,
            away_team=b,
            duration=MIN25,
            scheduled_start=at(tournament, 9, 50 * i),
            field=table,
        )
    assert host_client.get(checks_url(rr)).json()["checks"] == []


def test_continue_mentions_internal_matches_and_unpublished_changes(host_client, rr, tournament):
    slot_25(tournament)
    table = open_field(tournament)
    first = MatchFactory(
        stage=rr,
        home_team=rr.teams[0],
        away_team=rr.teams[1],
        duration=MIN25,
        scheduled_start=at(tournament, 9),
        field=table,
        visibility="internal",
    )
    MatchFactory(
        stage=rr,
        home_team=rr.teams[2],
        away_team=rr.teams[3],
        duration=MIN25,
        scheduled_start=at(tournament, 9, 50),
        field=table,
        visibility="internal",
    )
    checks = host_client.get(checks_url(rr)).json()["checks"]
    assert "2 matches are still internal (teams cannot see them)." in checks
    publishing.set_visibility(tournament, [first.pk], "publish")
    first.refresh_from_db()
    first.scheduled_start = at(tournament, 9, 25)
    first.save()
    checks = host_client.get(checks_url(rr)).json()["checks"]
    assert "1 match is still internal (teams cannot see them)." in checks
    assert "1 match has changes not published." in checks


def test_a_stage_with_no_fixtures_says_so(host_client, rr):
    assert "No fixtures have been generated" in host_client.get(checks_url(rr)).json()["checks"][0]


def test_step_8_can_add_its_own_checks(host_client, placed, monkeypatch):
    monkeypatch.setattr(
        stage_fixtures_page,
        "EXTRA_CHECKS",
        [lambda stage, matches: [f"{len(matches)} matches are still internal."]],
    )
    assert "2 matches are still internal." in host_client.get(checks_url(placed)).json()["checks"]


def test_the_checks_need_the_schedule_view_and_a_soccer_stage(client_for, public_tournament, rr):
    assert client_for("anon").get(checks_url(rr)).status_code in (302, 403, 404)
    rescue = StageFactory(league=rr.league, league_app="rescue", stage_type="line", order=5)
    # Other sports have nothing to check here: an empty answer, no soccer data.
    assert client_for("host").get(checks_url(rescue)).json()["checks"] == []
