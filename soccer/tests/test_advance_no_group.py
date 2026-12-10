"""Advance from a group phase with teams that have no group (Q54 a): a warning names them."""

import re

import pytest
from django.urls import reverse

from core.models import StageEntry
from core.setup import wizard
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.services import auto_seed
from soccer.stages import series
from soccer.tests.test_stage_series import _groups, _play_groups, _teams

pytestmark = pytest.mark.django_db

PREFIX = "Not placed, no group:"


def _url(stage, name):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


@pytest.fixture
def phases(tournament):
    """A played group phase of 8 teams (2 groups) and a 4-team knockout that takes the top 2."""
    wizard.enable(tournament)
    league = LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest")
    _teams(league, 8)
    series.apply_series(league, _groups())
    groups_stage, finals = league.stages.order_by("order")
    _play_groups(groups_stage)
    return league, groups_stage, finals


def _without_group(league, groups_stage, *names):
    for i, name in enumerate(names, start=20):
        team = TeamFactory(league=league, name=name, seed=i)
        StageEntry.objects.create(stage=groups_stage, team=team, group=None)


# clause: B-061.1
def test_the_teams_without_a_group_are_named_in_the_pick_list_order(host_client, phases):
    league, groups_stage, finals = phases
    _without_group(league, groups_stage, "Zebra", "Late")

    html = host_client.get(_url(finals, "soccer:advance_preview")).content.decode()

    assert f"{PREFIX} Late, Zebra." in html
    # The pick list further down lists them in the same order.
    picks = html[html.index('id="advance-picks"') :]
    assert picks.index(">Late</label>") < picks.index(">Zebra</label>")


# clause: B-061.2
def test_advancing_is_still_allowed_and_leaves_them_out(host_client, phases):
    league, groups_stage, finals = phases
    _without_group(league, groups_stage, "Late")

    resp = host_client.post(_url(finals, "soccer:advance_confirm"))

    assert resp.status_code == 302 and "advance/report/" in resp.url
    assert sorted(finals.entries.values_list("team__seed", flat=True)) == [1, 2, 3, 4]
    assert not finals.entries.filter(team__name="Late").exists()


# clause: B-061.3
def test_no_warning_when_every_team_has_a_group(host_client, phases):
    _league, _groups_stage, finals = phases

    html = host_client.get(_url(finals, "soccer:advance_preview")).content.decode()

    assert PREFIX not in html


# clause: B-061.4
def test_the_warning_looks_like_the_pick_lists_other_warning(host_client, phases):
    league, groups_stage, finals = phases
    _without_group(league, groups_stage, "Late")

    html = host_client.get(_url(finals, "soccer:advance_preview")).content.decode()

    assert re.search(
        r'<div class="alert alert-warning" role="status" id="advance-no-group">'
        rf"{PREFIX} Late\.</div>",
        html,
    )


# clause: B-061.5
def test_reset_to_source_and_the_seeding_service_are_unchanged(host_client, phases):
    league, groups_stage, finals = phases
    _without_group(league, groups_stage, "Late")

    page = host_client.get(_url(finals, "tournament:entry_populate_from_source"))

    assert page.status_code == 200
    assert PREFIX not in page.content.decode()
    auto_seed.auto_seed_from_source(finals)
    assert sorted(finals.entries.values_list("team__seed", flat=True)) == [1, 2, 3, 4]
