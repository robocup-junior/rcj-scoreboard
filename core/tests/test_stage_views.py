"""Stage edit / delete views."""

from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.models import Stage
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _url(name, league, stage=None, abbrev=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": abbrev or league.abbrev}
    if stage is not None:
        kwargs["pk"] = stage.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


@pytest.mark.parametrize("name", ["stage_edit", "stage_delete"])
def test_stage_of_another_league_404s(host_client, league, name):
    foreign = StageFactory(league=LeagueFactory(tournament=league.tournament, abbrev="VIS"))
    assert host_client.get(_url(name, league, foreign)).status_code == 404


@pytest.mark.parametrize("name", ["stage_edit", "stage_delete"])
def test_rescue_stage_is_not_reachable_through_soccer_stage_views(host_client, league, name):
    rescue_stage = StageFactory(league=league, league_app="rescue", stage_type="line")
    assert host_client.get(_url(name, league, rescue_stage)).status_code == 404


def test_edit_without_config_value_re_renders(host_client, stage):
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    response = host_client.post(
        _url("stage_edit", stage.league, stage), {"name": "Groups", "stage_type": STAGE_TYPE_SWISS}
    )
    assert response.status_code == 400
    stage.refresh_from_db()
    assert stage.stage_type != STAGE_TYPE_SWISS
    assert SoccerStageConfig.objects.get(stage=stage).swiss_rounds is None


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


def test_edit_form_shows_the_stages_own_third_place_choice(host_client, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4, third_place_match=False)
    response = host_client.get(_url("stage_edit", league, stage))
    assert response.context["form"].initial["third_place_match"] is False


def test_a_cut_without_a_source_is_refused(host_client, league):
    StageFactory(league=league, order=1, name="Swiss", stage_type=STAGE_TYPE_SWISS)
    later = StageFactory(league=league, order=2, name="Later", stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfig.objects.create(stage=later, swiss_rounds=2)
    response = host_client.post(
        _url("stage_edit", league, later),
        {
            "name": "Later",
            "stage_type": STAGE_TYPE_SWISS,
            "swiss_rounds": 2,
            "takes_left_out": "on",
        },
    )
    assert response.status_code == 400
    later.soccer_config.refresh_from_db()
    assert not later.soccer_config.takes_left_out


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
    assert page.count("disabled") >= 2 and "delete all matches of this stage to change this" in page

    response = host_client.post(
        _url("stage_edit", league, finals),
        _finals_post(finals, seed_source_stage=other.pk, takes_left_out="on"),
    )

    assert response.status_code == 302
    finals.soccer_config.refresh_from_db()
    assert finals.soccer_config.seed_source_stage == swiss
    assert finals.soccer_config.takes_to_place == 4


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
