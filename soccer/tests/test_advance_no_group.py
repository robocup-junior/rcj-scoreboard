"""Advance from a group phase with teams that have no group (Q54 a): a warning names them."""

import pytest
from django.urls import reverse

from core.models import StageEntry
from core.setup import wizard
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.services import auto_seed
from soccer.stages import series
from soccer.tests.stage_series_helpers import _groups, _play_groups, _teams

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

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
# clause: B-061.2
# clause: B-061.3
# clause: B-061.5
def test_the_teams_without_a_group_are_named_left_out_of_advancing_and_the_reset_is_unchanged(
    host_client, phases
):
    league, groups_stage, finals = phases
    preview = _url(finals, "soccer:advance_preview")
    # No warning when every team has a group.
    assert PREFIX not in host_client.get(preview).content.decode()

    _without_group(league, groups_stage, "Zebra", "Late")
    html = host_client.get(preview).content.decode()
    assert f"{PREFIX} Late, Zebra." in html
    # The pick list further down lists them in the same order.
    picks = html[html.index('id="advance-picks"') :]
    assert picks.index(">Late</label>") < picks.index(">Zebra</label>")

    # Reset to source and the seeding service are unchanged.
    page = host_client.get(_url(finals, "tournament:entry_populate_from_source"))
    assert page.status_code == 200
    assert PREFIX not in page.content.decode()
    auto_seed.auto_seed_from_source(finals)
    assert sorted(finals.entries.values_list("team__seed", flat=True)) == [1, 2, 3, 4]

    # Advancing is still allowed and leaves them out.
    resp = host_client.post(_url(finals, "soccer:advance_confirm"))
    assert resp.status_code == 302 and "advance/report/" in resp.url
    assert sorted(finals.entries.values_list("team__seed", flat=True)) == [1, 2, 3, 4]
    assert not finals.entries.filter(team__name__in=["Late", "Zebra"]).exists()
