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
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


def _url(name, league, stage=None, abbrev=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": abbrev or league.abbrev}
    if stage is not None:
        kwargs["pk"] = stage.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _other_league(league, abbrev):
    return LeagueFactory(tournament=league.tournament, abbrev=abbrev)


class _AutoPairInputs(HTMLParser):
    """The inputs of the automatic-pairing box on the stage page, as a browser sees them."""

    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "auto_pair_next_round":
            self.found.append(attrs)


BACK = "/back/to/fixtures/"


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


def test_delete_removes_stage_and_config_and_refuses_a_used_one(host_client, stage, league):
    for block, message in (
        (_add_entry, b"entered team"),
        (_played, b"played match"),
        (_seed_another_stage, b"seed source"),
    ):
        used = StageFactory(league=league)
        block(used)
        response = host_client.post(_url("stage_delete", league, used))
        assert response.status_code == 200
        assert Stage.objects.filter(pk=used.pk).exists()
        assert message in response.content.lower()
    assert host_client.delete(_url("stage_delete", league, used)).status_code == 405
    assert Stage.objects.filter(pk=used.pk).exists()

    SoccerStageConfigFactory(stage=stage)
    response = host_client.post(_url("stage_delete", stage.league, stage))
    assert response["Location"] == _url("league_detail", stage.league)
    assert not Stage.objects.filter(pk=stage.pk).exists()
    assert not SoccerStageConfig.objects.filter(stage=stage).exists()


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


def test_a_stage_takes_its_teams_from_an_earlier_one_with_a_cut(host_client, league):
    # A cut needs a source, and a source cannot be a later stage.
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
    first = StageFactory(league=league, order=0, name="First")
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

    # The receiving stage's form edits the cut; the source's form only shows it.
    league = _other_league(league, "CUT")
    swiss, finals = _feeding_pair(league, cut=4)
    page = host_client.get(_url("stage_edit", league, finals)).content.decode()
    assert "Teams come from" in page
    assert "Takes the teams the stage before left out" in page
    assert "Takes up to place" not in page and "Takes from place" not in page
    response = host_client.post(
        _url("stage_edit", league, finals), _finals_post(finals, seed_source_stage=swiss.pk)
    )
    assert response.status_code == 302
    finals.soccer_config.refresh_from_db()
    # Derived from the knockout size (4), stored on the receiving stage.
    assert (finals.soccer_config.takes_from_place, finals.soccer_config.takes_to_place) == (1, 4)
    html_text = host_client.get(_url("stage_edit", league, swiss)).content.decode()
    assert "data-stage-cut-readonly" in html_text
    assert f'href="{_url("stage_edit", league, finals)}"' in html_text
    assert "takes places 1-4" in html_text
    assert "takes_left_out" not in html_text and "seed_source_stage" not in html_text
    # Posting a cut to the source stage's form changes nothing.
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
    finals.soccer_config.refresh_from_db()
    assert finals.soccer_config.takes_to_place == 4
    # The receiving stage keeps its source unless it is cleared.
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

    # A seeded stage can be set back to "entered by hand".
    league = _other_league(league, "SEED")
    source = StageFactory(league=league, league_app="soccer", order=1)
    stage = StageFactory(league=league, league_app="soccer", order=2)
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=2, seed_source_stage=source)
    page = host_client.get(_url("stage_edit", league, stage)).content.decode()
    rows = pick_rows(page, "seed_source_stage")
    assert rows[0][:2] == ("", "Entered by hand") and (str(source.pk), source.name, True) in [
        (v, label.replace(" (" + league.name + ")", ""), on) for v, label, on in rows
    ]
