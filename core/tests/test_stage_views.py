"""Stage create / edit / delete views."""

import html
from html.parser import HTMLParser
from unittest import mock

import pytest
from django.urls import reverse

from core.mixins import StageScopedMixin
from core.models import Stage
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
)
from soccer.fixtures import generate_swiss_round
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _url(name, league, stage=None, abbrev=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": abbrev or league.abbrev}
    if stage is not None:
        kwargs["pk"] = stage.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def test_create_404s_for_a_league_of_another_tournament(host_client, tournament):
    LeagueFactory(abbrev="VIS")
    url = reverse("tournament:stage_create", kwargs={"slug": tournament.slug, "abbrev": "VIS"})
    assert host_client.get(url).status_code == 404


@pytest.mark.parametrize("name", ["stage_edit", "stage_delete"])
def test_stage_of_another_league_404s(host_client, league, name):
    foreign = StageFactory(league=LeagueFactory(tournament=league.tournament, abbrev="VIS"))
    assert host_client.get(_url(name, league, foreign)).status_code == 404


def test_create_404s_for_a_rescue_league(host_client, tournament):
    rescue = LeagueFactory(
        tournament=tournament,
        abbrev="RSC",
        league_type="rescue",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    response = host_client.post(
        _url("stage_create", rescue),
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 1},
    )
    assert response.status_code == 404
    assert not rescue.stages.exists()


@pytest.mark.parametrize("name", ["stage_edit", "stage_delete", "stage_create_next"])
def test_rescue_stage_is_not_reachable_through_soccer_stage_views(host_client, league, name):
    rescue_stage = StageFactory(league=league, league_app="rescue", stage_type="line")
    assert host_client.get(_url(name, league, rescue_stage)).status_code == 404


def test_create_writes_stage_and_soccer_config(host_client, league):
    response = host_client.post(
        _url("stage_create", league),
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 2},
    )
    assert response["Location"] == _url("league_detail", league)
    stage = Stage.objects.get(league=league)
    assert (stage.name, stage.stage_type, stage.league_app) == ("Groups", "round_robin", "soccer")
    assert (stage.status, stage.order) == (Stage.Status.DRAFT, 1)
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.rr_legs, config.swiss_rounds, config.se_bracket_size) == (2, None, None)


def test_create_without_config_value_re_renders(host_client, league):
    url = _url("stage_create", league)
    response = host_client.post(url, {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN})
    assert response.status_code == 400
    assert not league.stages.exists()
    assert not SoccerStageConfig.objects.exists()


def test_create_appends_order(host_client, league):
    StageFactory(league=league, order=1)
    StageFactory(league=league, order=4)
    data = {"name": "Finals", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 4}
    host_client.post(_url("stage_create", league), data)
    assert league.stages.get(name="Finals").order == 5


def test_edit_changes_type_and_swaps_config(host_client, stage):
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    response = host_client.post(
        _url("stage_edit", stage.league, stage),
        {"name": "Renamed", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 6},
    )
    assert response.status_code == 302
    stage.refresh_from_db()
    assert (stage.name, stage.stage_type) == ("Renamed", STAGE_TYPE_SWISS)
    config = SoccerStageConfig.objects.get(stage=stage)
    assert (config.rr_legs, config.swiss_rounds) == (None, 6)


class _AutoPairInputs(HTMLParser):
    """The inputs of the automatic-pairing box on the stage page, as a browser sees them."""

    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "auto_pair_next_round":
            self.found.append(attrs)


def _auto_pair_post(client, stage, *, ticked):
    """Post the stage page as a browser would, with the automatic-pairing box ticked or not."""
    url = _url("stage_edit", stage.league, stage)
    parser = _AutoPairInputs()
    parser.feed(client.get(url).content.decode())
    assert any(i.get("type") == "checkbox" for i in parser.found)
    posted = [i["value"] for i in parser.found if i.get("type") != "checkbox"]
    if ticked:
        posted.append("on")
    data = {"name": stage.name, "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 3}
    return client.post(url, {**data, "auto_pair_next_round": posted})


def _swiss_stage(league, *, auto):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfig.objects.create(stage=stage, swiss_rounds=3, auto_pair_next_round=auto)
    return stage


def test_edit_from_a_form_without_the_auto_pairing_box_keeps_the_setting(host_client, league):
    """A page opened before the box existed posts no box: the setting stays on (B-022)."""
    stage = _swiss_stage(league, auto=True)
    response = host_client.post(
        _url("stage_edit", league, stage),
        {"name": "Renamed", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 3},
    )
    assert response.status_code == 302
    stage.refresh_from_db()
    assert stage.name == "Renamed"
    assert SoccerStageConfig.objects.get(stage=stage).auto_pair_next_round is True


@pytest.mark.parametrize(("before", "ticked"), [(True, False), (False, True), (True, True)])
def test_edit_with_the_auto_pairing_box_saves_what_is_ticked(host_client, league, before, ticked):
    stage = _swiss_stage(league, auto=before)
    assert _auto_pair_post(host_client, stage, ticked=ticked).status_code == 302
    assert SoccerStageConfig.objects.get(stage=stage).auto_pair_next_round is ticked


def test_edit_to_another_type_switches_auto_pairing_off(host_client, league):
    stage = _swiss_stage(league, auto=True)
    response = host_client.post(
        _url("stage_edit", league, stage),
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 1},
    )
    assert response.status_code == 302
    assert SoccerStageConfig.objects.get(stage=stage).auto_pair_next_round is False


BACK = "/back/to/fixtures/"


@pytest.mark.parametrize(("next_value", "back"), [(BACK, True), ("https://evil.com/", False)])
def test_edit_round_trips_to_a_safe_next(host_client, stage, next_value, back):
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    url = _url("stage_edit", stage.league, stage)
    page = host_client.get(url, {"next": next_value})
    assert (f'name="next" value="{BACK}"' in page.content.decode()) is back
    assert page.context["cancel_url"] == (BACK if back else _url("league_detail", stage.league))
    data = {"name": "Renamed", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 2}
    response = host_client.post(url, {**data, "next": next_value})
    assert response["Location"] == (BACK if back else _url("league_detail", stage.league))


def test_delete_removes_stage_and_config(host_client, stage):
    SoccerStageConfigFactory(stage=stage)
    response = host_client.post(_url("stage_delete", stage.league, stage))
    assert response["Location"] == _url("league_detail", stage.league)
    assert not Stage.objects.filter(pk=stage.pk).exists()
    assert not SoccerStageConfig.objects.exists()


def _add_entry(stage):
    StageEntryFactory(stage=stage)


def _played(stage):
    from soccer.models import Match
    from soccer.tests.factories import MatchFactory

    match = MatchFactory(stage=stage)
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=1, away_goals=0, home_points=3, away_points=0
        )


def _seed_another_stage(stage):
    dependent = StageFactory(league=stage.league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfig.objects.create(stage=dependent, se_bracket_size=2, seed_source_stage=stage)


@pytest.mark.parametrize(
    ("block", "message"),
    [
        (_add_entry, b"entered team"),
        (_played, b"played match"),
        (_seed_another_stage, b"seed source"),
    ],
)
def test_delete_refusals(host_client, stage, block, message):
    block(stage)
    response = host_client.post(_url("stage_delete", stage.league, stage))
    assert response.status_code == 200
    assert Stage.objects.filter(pk=stage.pk).exists()
    assert message in response.content.lower()


def test_delete_rejects_http_delete(host_client, stage):
    _played(stage)
    _add_entry(stage)
    assert host_client.delete(_url("stage_delete", stage.league, stage)).status_code == 405
    assert Stage.objects.filter(pk=stage.pk).exists()


# --- generate next stage ---------------------------------------------------

SINGLE_ELIM = {"name": "Finals", "stage_type": STAGE_TYPE_SINGLE_ELIM, "se_bracket_size": 4}
ROUND_ROBIN = {"name": "Round 2", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 1}


def _next_url(source, abbrev=None):
    return _url("stage_create_next", source.league, source, abbrev)


def _errors(response):
    return [m.message for m in response.context["messages"] if m.level_tag == "error"]


@pytest.fixture
def played(stage):
    report_match(MatchFactory(stage=stage), 2, 0)
    return stage


def test_next_stage_form_prefills_the_finals_and_names_the_source(host_client, played):
    response = host_client.get(_next_url(played))
    assert response.context["form"].initial == {
        "name": "Finals",
        "stage_type": STAGE_TYPE_SINGLE_ELIM,
        "seed_source_stage": played.pk,
        "se_bracket_size": "2",  # a round robin of the league's 2 teams: the Final (X03)
        "swiss_rounds": 1,  # the Swiss rounds suggested for the league's 2 teams
        "third_place_match": False,
    }
    assert "Seeding from <strong>Round 1</strong>" in response.content.decode()
    assert (
        "Seeding from" not in host_client.get(_url("stage_create", played.league)).content.decode()
    )
    # A finished source has no early-exit warning.
    assert response.context["early_exit"] is None
    assert "be played" not in response.content.decode()


def test_next_stage_single_elim_is_seeded_from_the_source_and_opens_advance(host_client, played):
    response = host_client.post(_next_url(played), SINGLE_ELIM)
    new = played.league.stages.get(name="Finals")
    assert (new.order, new.league_app) == (played.order + 1, "soccer")
    config = new.soccer_config
    assert (config.se_bracket_size, config.seed_source_stage) == (4, played)
    assert response["Location"] == reverse(
        "soccer:advance_preview",
        kwargs={"slug": new.league.tournament.slug, "abbrev": new.league.abbrev, "pk": new.pk},
    )
    # The source has fewer than 4 teams: the stage stays empty and points at the Fixtures button.
    assert [m.message for m in response.wsgi_request._messages] == [
        "Finals could not be filled from Round 1 automatically. "
        "Review the teams on Fixtures, then use the button there to fill them."
    ]
    assert not new.entries.exists()


def test_next_stage_round_robin_is_seeded_from_the_source(host_client, played):
    for match in played.matches.all():
        StageEntryFactory(stage=played, team=match.home_team)
        StageEntryFactory(stage=played, team=match.away_team)
    response = host_client.post(_next_url(played), ROUND_ROBIN, follow=True)
    new = played.league.stages.get(name="Round 2")
    assert new.soccer_config.seed_source_stage == played
    assert sorted(new.entries.values_list("seed", flat=True)) == [1, 2]
    assert any("seeded by their ranking" in m.message for m in response.context["messages"])


SWISS = {"name": "Swiss 2", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 2}


@pytest.fixture
def swiss_source(league):
    """A one-round Swiss stage over four teams, all matches reported: T0 > T2 > T1 > T3."""
    stage = StageFactory(league=league, name="Swiss 1", stage_type=STAGE_TYPE_SWISS, order=1)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=1)
    teams = [TeamFactory(league=league, name=f"T{i}", start_number=i + 1) for i in range(4)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    round_ = StageRoundFactory(stage=stage, index=1)
    for home, away in [(teams[0], teams[1]), (teams[2], teams[3])]:
        report_match(
            MatchFactory(stage=stage, stage_round=round_, home_team=home, away_team=away), 2, 1
        )
    return stage


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        # 4 teams play the Swiss: the Final, 1st v 2nd only.
        (0, ("2", False)),
        # 6 teams: the Final and the third-place match (3rd v 4th).
        (2, ("2", True)),
        # 9 teams: Semi-finals, Final and third-place match (a bracket of 4).
        (5, ("4", True)),
    ],
)
def test_next_stage_after_swiss_suggests_the_finals_for_its_teams(
    host_client, swiss_source, extra, expected
):
    for i in range(extra):
        team = TeamFactory(league=swiss_source.league, name=f"X{i}", start_number=10 + i)
        StageEntryFactory(stage=swiss_source, team=team)
    initial = host_client.get(_next_url(swiss_source)).context["form"].initial
    assert (initial["se_bracket_size"], initial["third_place_match"]) == expected


@pytest.mark.parametrize(
    ("teams", "groups", "expected"),
    [
        (6, 0, ("2", True)),  # round robin of 6: the Final and the third-place match
        (6, 2, ("4", True)),  # a group phase still suggests the bracket of 4
    ],
)
def test_next_stage_after_round_robin_suggests_the_finals_for_its_teams(
    host_client, league, teams, groups, expected
):
    stage = StageFactory(league=league, name="RR", stage_type=STAGE_TYPE_ROUND_ROBIN, order=1)
    SoccerStageConfigFactory(stage=stage)
    for i in range(teams):
        team = TeamFactory(league=league, name=f"T{i}", start_number=i + 1)
        StageEntryFactory(stage=stage, team=team, group=i % groups + 1 if groups else None)
    initial = host_client.get(_next_url(stage)).context["form"].initial
    assert (str(initial["se_bracket_size"]), initial["third_place_match"]) == expected


def test_next_stage_suggests_swiss_rounds_for_the_teams_of_its_source(host_client, swiss_source):
    # 16 league teams would suggest 5 rounds; the source's 4 teams admit at most 3, and the
    # create view checks the rounds against those 4.
    for i in range(12):
        TeamFactory(league=swiss_source.league, name=f"X{i}", start_number=10 + i)
    initial = host_client.get(_next_url(swiss_source)).context["form"].initial
    assert initial["swiss_rounds"] == 3


def test_a_swiss_stage_created_after_the_first_finishes_starts_with_its_teams_by_ranking(
    host_client, swiss_source
):
    host_client.post(_url("stage_create", swiss_source.league), SWISS)
    new = swiss_source.league.stages.get(name="Swiss 2")
    assert new.soccer_config.seed_source_stage == swiss_source
    assert list(new.entries.order_by("seed").values_list("team__name", "seed")) == [
        ("T0", 1),
        ("T2", 2),
        ("T1", 3),
        ("T3", 4),
    ]


def test_a_new_stage_uses_the_source_stage_that_was_chosen_not_the_last_one(
    host_client, swiss_source
):
    league = swiss_source.league
    # A later, empty stage sits between the chosen source and the new stage.
    StageFactory(league=league, name="Middle", order=2)
    response = host_client.post(
        _url("stage_create", league),
        {
            **SWISS,
            "swiss_rounds": 1,
            "seed_source_stage": swiss_source.pk,
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    msgs = [m.message for m in response.wsgi_request._messages]
    new = league.stages.get(name="Swiss 2")
    config = new.soccer_config
    assert config.seed_source_stage == swiss_source
    # Filled from the chosen stage's ranking, not from the empty "Middle" stage.
    assert list(new.entries.order_by("seed").values_list("team__name", flat=True)) == [
        "T0",
        "T2",
        "T1",
        "T3",
    ], msgs


def test_a_new_stage_entered_by_hand_has_no_source_even_with_earlier_stages(
    host_client, swiss_source
):
    league = swiss_source.league
    host_client.post(_url("stage_create", league), {**SWISS, "seed_source_stage": ""})
    new = league.stages.get(name="Swiss 2")
    assert new.soccer_config.seed_source_stage is None
    assert sorted(new.entries.values_list("team__name", flat=True)) == ["T0", "T1", "T2", "T3"]


def test_a_swiss_stage_created_before_the_first_finishes_is_empty_and_says_why(
    host_client, swiss_source
):
    with unlogged_writes("test data: reopen the source's matches"):
        swiss_source.matches.update(status=Match.Status.SCHEDULED)
    host_client.post(_url("stage_create", swiss_source.league), SWISS)
    new = swiss_source.league.stages.get(name="Swiss 2")
    assert new.soccer_config.seed_source_stage == swiss_source
    assert not new.entries.exists()
    body = host_client.get(_url("entry_list", new.league, new)).content.decode()
    assert "Teams come from Swiss 1 once it" in body


def test_swiss_rounds_are_checked_against_the_teams_a_later_stage_takes(host_client, swiss_source):
    response = host_client.post(
        _url("stage_create", swiss_source.league), {**SWISS, "swiss_rounds": 4}
    )
    assert response.status_code == 400
    assert swiss_source.league.stages.count() == 1


def test_swiss_rounds_are_checked_at_creation_before_the_source_finishes(host_client, swiss_source):
    with unlogged_writes("test data: reopen the source's matches"):
        swiss_source.matches.update(status=Match.Status.SCHEDULED)
    response = host_client.post(
        _url("stage_create", swiss_source.league), {**SWISS, "swiss_rounds": 4}
    )
    assert response.status_code == 400
    assert "4 teams admits at most 3 rounds" in response.content.decode()
    assert swiss_source.league.stages.count() == 1


def test_notice_counts_the_source_teams_missing_from_the_entries(host_client, swiss_source):
    host_client.post(_url("stage_create", swiss_source.league), SWISS)
    new = swiss_source.league.stages.get(name="Swiss 2")
    new.entries.filter(team__name="T3").delete()
    body = host_client.get(_url("entry_list", new.league, new)).content.decode()
    assert "3 of 4 teams from Swiss 1 are entered." in body


def test_next_stage_invalid_form_re_renders_without_creating(host_client, played):
    response = host_client.post(_next_url(played), {"name": "Finals", "stage_type": "single_elim"})
    assert response.status_code == 400
    assert played.league.stages.count() == 1


def _make_non_last(stage):
    StageFactory(league=stage.league, order=stage.order + 1)


def _make_unplayed(stage):
    Match.objects.filter(stage=stage).delete()


def _make_scheduled(stage):
    MatchFactory(stage=stage)


def _make_cancelled_only(stage):
    with unlogged_writes("test data: cancelled matches"):
        Match.objects.filter(stage=stage).update(status=Match.Status.CANCELLED)


@pytest.mark.parametrize(
    ("spoil", "cause"),
    [
        (_make_non_last, None),
        (_make_unplayed, "no matches yet"),
        (_make_scheduled, "still has 1 match(es) scheduled."),
        (_make_cancelled_only, "it has no reported matches (all were cancelled)"),
    ],
)
def test_next_stage_refuses_an_ineligible_source(host_client, played, spoil, cause):
    spoil(played)
    before = played.league.stages.count()
    response = host_client.post(_next_url(played), SINGLE_ELIM, follow=True)
    assert response.redirect_chain[-1][0] == _url("league_detail", played.league)
    assert played.league.stages.count() == before
    [message] = _errors(response)
    if cause:  # the refusal names only the cause that applies
        assert cause in message
        assert "Swiss" not in message


def _swiss_with_rounds_left(league, *, report=True):
    swiss = StageFactory(league=league, name="Swiss", stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=swiss, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=swiss)
    generate_swiss_round(swiss)
    if report:
        for match in swiss.matches.all():
            report_match(match, 1, 0)
    return swiss


def test_next_stage_ends_a_swiss_source_early_and_warns_on_the_form(host_client, league):
    swiss = _swiss_with_rounds_left(league)
    page = host_client.get(_next_url(swiss))
    assert page.context["early_exit"] == "Rounds 2\u20133"
    assert "Rounds 2\u20133 won't be played" in html.unescape(page.content.decode())
    host_client.post(_next_url(swiss), SINGLE_ELIM)
    assert league.stages.filter(name="Finals").exists()


def test_next_stage_refuses_a_swiss_source_with_matches_scheduled(host_client, league):
    swiss = _swiss_with_rounds_left(league, report=False)
    response = host_client.post(_next_url(swiss), SINGLE_ELIM, follow=True)
    assert league.stages.count() == 1
    [message] = _errors(response)
    assert "it still has 2 match(es) scheduled" in message
    assert "Generate next stage now" in message
    assert "lower the Swiss rounds in Edit" in message


def test_next_stage_refuses_a_swiss_source_whose_round_count_is_missing(host_client, league):
    swiss = _swiss_with_rounds_left(league)
    SoccerStageConfig.objects.filter(stage=swiss).delete()
    response = host_client.post(_next_url(swiss), SINGLE_ELIM, follow=True)
    assert league.stages.count() == 1
    assert "round count is missing" in _errors(response)[0]


def test_next_stage_double_submit_creates_one_stage(host_client, played):
    assert host_client.post(_next_url(played), SINGLE_ELIM).status_code == 302
    response = host_client.post(_next_url(played), SINGLE_ELIM, follow=True)
    assert played.league.stages.count() == 2
    assert len(_errors(response)) == 1


def test_next_stage_404s_when_the_source_vanished_before_the_locked_re_fetch(host_client, played):
    gone = Stage(pk=played.pk + 1000, league=played.league, league_app="soccer")
    with mock.patch.object(StageScopedMixin, "stage", new=gone):
        response = host_client.post(_next_url(played), SINGLE_ELIM)
    assert response.status_code == 404
    assert played.league.stages.count() == 1


def test_next_stage_post_for_a_stage_of_another_league_404s(host_client, played):
    other = LeagueFactory(tournament=played.league.tournament, abbrev="VIS")
    assert host_client.post(_next_url(played, abbrev=other.abbrev), SINGLE_ELIM).status_code == 404
    assert not Stage.objects.filter(name="Finals").exists()


def test_first_stage_enters_every_league_team(host_client, league):
    teams = TeamFactory.create_batch(3, league=league)
    TeamFactory(league=LeagueFactory(tournament=league.tournament, abbrev="VIS"))
    data = {"name": "Swiss", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 2}
    response = host_client.post(_url("stage_create", league), data, follow=True)
    stage = league.stages.get()
    assert {e.team for e in stage.entries.all()} == set(teams)
    assert f"Entered all 3 teams from {league.abbrev}" in response.content.decode()


def test_later_stage_starts_without_entries(host_client, stage):
    TeamFactory.create_batch(2, league=stage.league)
    data = {"name": "Knockout", "stage_type": STAGE_TYPE_SINGLE_ELIM, "se_bracket_size": 4}
    host_client.post(_url("stage_create", stage.league), data)
    assert not stage.league.stages.get(name="Knockout").entries.exists()


@pytest.mark.parametrize(("rounds", "created"), [(3, True), (4, False)])
def test_first_swiss_stage_checks_rounds_against_the_league_teams(
    host_client, league, rounds, created
):
    TeamFactory.create_batch(4, league=league)
    data = {"name": "Swiss", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": rounds}
    response = host_client.post(_url("stage_create", league), data)
    assert league.stages.exists() is created
    if not created:
        assert "at most 3 rounds" in response.content.decode()


def test_new_stage_form_starts_with_the_default_name_and_the_third_place_tick_on(
    host_client, league
):
    form = host_client.get(_url("stage_create", league)).context["form"]
    assert form["name"].value() == "Group stage"
    assert "rounds are created inside it" in form.fields["name"].help_text
    assert form.initial["third_place_match"] is True


def test_edit_form_shows_the_stages_own_third_place_choice(host_client, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4, third_place_match=False)
    response = host_client.get(_url("stage_edit", league, stage))
    assert response.context["form"].initial["third_place_match"] is False


def test_a_later_stage_takes_its_teams_from_an_earlier_one_and_sets_the_cut(host_client, league):
    swiss = StageFactory(league=league, order=1, name="Swiss", stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfig.objects.create(stage=swiss, swiss_rounds=3)
    page = host_client.get(_url("stage_create", league)).content.decode()
    assert "Teams come from" in page
    assert "Takes the teams the stage before left out" in page

    response = host_client.post(
        _url("stage_create", league),
        {
            "name": "Finals",
            "stage_type": STAGE_TYPE_SINGLE_ELIM,
            "se_bracket_size": 4,
            "seed_source_stage": swiss.pk,
        },
    )

    assert response.status_code == 302
    finals = league.stages.get(name="Finals")
    assert finals.soccer_config.seed_source_stage == swiss
    assert finals.soccer_config.takes_to_place == 4  # the receiving stage stores its places


def test_a_cut_without_a_source_is_refused(host_client, league):
    StageFactory(league=league, order=1, name="Swiss", stage_type=STAGE_TYPE_SWISS)
    response = host_client.post(
        _url("stage_create", league),
        {
            "name": "Finals",
            "stage_type": STAGE_TYPE_SWISS,
            "swiss_rounds": 2,
            "takes_left_out": "on",
        },
    )
    assert response.status_code == 400
    assert not league.stages.filter(name="Finals").exists()


def test_a_stage_cannot_take_its_teams_from_a_later_stage(host_client, league):
    first = StageFactory(league=league, order=1, name="First")
    later = StageFactory(league=league, order=2, name="Later")
    host_client.post(
        _url("stage_edit", first.league, first),
        {
            "name": "First",
            "stage_type": STAGE_TYPE_SWISS,
            "swiss_rounds": 2,
            "seed_source_stage": later.pk,
        },
    )
    assert not SoccerStageConfig.objects.filter(stage=first, seed_source_stage=later).exists()


def _feeding_pair(league, cut=4):
    swiss = StageFactory(league=league, order=1, name="Swiss", stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfig.objects.create(stage=swiss, swiss_rounds=3)
    finals = StageFactory(league=league, order=2, name="Finals", stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfig.objects.create(
        stage=finals, se_bracket_size=4, seed_source_stage=swiss, takes_to_place=cut
    )
    return swiss, finals


def _finals_post(finals, **extra):
    return {
        "name": finals.name,
        "stage_type": STAGE_TYPE_SINGLE_ELIM,
        "se_bracket_size": 4,
        **extra,
    }


def test_the_receiving_stage_form_edits_the_cut_and_the_source_form_only_shows_it(
    host_client, league
):
    swiss, finals = _feeding_pair(league, cut=4)

    page = host_client.get(_url("stage_edit", league, finals)).content.decode()
    assert "Teams come from" in page
    assert "Takes the teams the stage before left out" in page
    assert "Takes up to place" not in page and "Takes from place" not in page

    response = host_client.post(
        _url("stage_edit", league, finals),
        _finals_post(finals, seed_source_stage=swiss.pk),
    )
    assert response.status_code == 302
    finals.soccer_config.refresh_from_db()
    # Derived from the knockout size (4), stored on the receiving stage.
    assert (finals.soccer_config.takes_from_place, finals.soccer_config.takes_to_place) == (1, 4)

    source_page = host_client.get(_url("stage_edit", league, swiss))
    html_text = source_page.content.decode()
    assert "data-stage-cut-readonly" in html_text
    assert f'href="{_url("stage_edit", league, finals)}"' in html_text
    assert "takes places 1-4" in html_text
    assert "takes_left_out" not in html_text and "seed_source_stage" not in html_text


def test_posting_a_cut_to_the_source_stage_form_changes_nothing(host_client, league):
    swiss, _finals = _feeding_pair(league, cut=4)

    response = host_client.post(
        _url("stage_edit", league, swiss),
        {
            "name": "Swiss",
            "stage_type": STAGE_TYPE_SWISS,
            "swiss_rounds": 3,
            "takes_left_out": "on",
        },
    )

    assert response.status_code == 302
    _finals.soccer_config.refresh_from_db()
    assert _finals.soccer_config.takes_to_place == 4


def test_the_receiving_stage_keeps_its_source_unless_it_is_cleared(host_client, league):
    swiss, finals = _feeding_pair(league)

    response = host_client.post(_url("stage_edit", league, finals), _finals_post(finals))

    assert response.status_code == 302
    finals.soccer_config.refresh_from_db()
    assert finals.soccer_config.seed_source_stage == swiss
    assert finals.soccer_config.takes_to_place == 4

    host_client.post(_url("stage_edit", league, finals), _finals_post(finals, seed_source_stage=""))

    finals.soccer_config.refresh_from_db()
    assert finals.soccer_config.seed_source_stage is None


def test_source_and_cut_are_locked_once_the_receiving_stage_has_matches(host_client, league):
    swiss, finals = _feeding_pair(league, cut=4)
    other = StageFactory(league=league, order=0, name="Group")
    MatchFactory(stage=finals)

    page = host_client.get(_url("stage_edit", league, finals)).content.decode()
    assert page.count("disabled") >= 2 and "Fixtures exist; unlock the team list to change." in page

    response = host_client.post(
        _url("stage_edit", league, finals),
        _finals_post(finals, seed_source_stage=other.pk, takes_left_out="on"),
    )

    assert response.status_code == 302
    finals.soccer_config.refresh_from_db()
    assert finals.soccer_config.seed_source_stage == swiss
    assert finals.soccer_config.takes_to_place == 4


# -- nothing is suggested after a stage that plays the final (H-N56 a) ----------------------------


def _knockout(league, size, **config):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=size, **config)
    return stage


def test_add_stage_after_a_final_starts_blank(host_client, league):
    _knockout(league, 2)
    form = host_client.get(_url("stage_create", league)).context["form"]
    assert form.initial["stage_type"] == "" and form.initial["name"] == ""
    assert form.fields["stage_type"].choices[0] == ("", "Choose a type")


def test_a_failed_add_stage_after_a_final_does_not_guess_the_type(host_client, league):
    from tests.helpers import pick_rows

    _knockout(league, 2)
    page = host_client.post(_url("stage_create", league), {"name": "X"}).content.decode()
    assert [row[2] for row in pick_rows(page, "stage_type")].count(True) == 0


def test_add_stage_after_semi_finals_keeps_its_default(host_client, league):
    _knockout(league, 4)
    form = host_client.get(_url("stage_create", league)).context["form"]
    assert form.initial.get("stage_type") != "" and form.initial["name"]


def test_next_stage_after_a_final_suggests_nothing_but_keeps_the_source(host_client, league):
    final = _knockout(league, 2)
    report_match(MatchFactory(stage=final), 2, 0)
    response = host_client.get(_url("stage_create_next", league, final))
    assert response.status_code == 200, _errors(response)
    form = response.context["form"]
    assert form.initial["name"] == "" and form.initial["stage_type"] == ""
    assert form.initial["seed_source_stage"] == final.pk


def test_a_fresh_stage_form_ticks_the_first_type_and_bracket_size_and_fills_one_leg(
    host_client, league
):
    from tests.helpers import pick_rows

    page = host_client.get(_url("stage_create", league)).content.decode()
    for name in ("stage_type", "se_bracket_size"):
        rows = pick_rows(page, name)
        assert [row[2] for row in rows].count(True) == 1 and rows[0][2], name
    assert 'type="number" name="rr_legs" value="1"' in page


def test_a_seeded_stage_can_be_set_back_to_entered_by_hand(host_client, league):
    from tests.helpers import pick_rows

    source = StageFactory(league=league, league_app="soccer", order=1)
    stage = StageFactory(league=league, league_app="soccer", order=2)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=2, seed_source_stage=source)
    page = host_client.get(_url("stage_edit", league, stage)).content.decode()
    rows = pick_rows(page, "seed_source_stage")
    assert rows[0][:2] == ("", "Entered by hand") and (str(source.pk), source.name, True) in [
        (v, label.replace(" (" + league.name + ")", ""), on) for v, label, on in rows
    ]
