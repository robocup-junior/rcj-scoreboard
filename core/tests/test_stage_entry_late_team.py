"""A team brought into a locked stage (ST-033) and the one-line Withdraw text (ST-035)."""

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import StageEntry
from core.tests.factories import TeamFactory
from soccer.fixtures.generate import generate_fixtures
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import make_soccer_stage, report_match
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

WITHDRAW_LINE = "Withdraw takes a team out of this stage; Re-activate undoes it."


def _url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"tournament:{name}", kwargs={**kwargs, **extra})


@pytest.fixture
def locked_swiss(league):
    """A Swiss stage of four teams whose round 1 is generated (team list locked) and drawn."""
    stage, _entries = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, league=league, swiss_rounds=3)
    for match in generate_fixtures(stage).round.matches.filter(is_bye=False):
        report_match(match, 1, 1)
    assert stage.entries.filter(frozen_at__isnull=False).count() == 4
    return stage


def facet_a_late_team_joins_a_locked_stage_without_touching_its_fixtures(host_client, locked_swiss):
    matches_before = list(Match.objects.filter(stage=locked_swiss).values_list("pk", "status"))
    late = TeamFactory(league=locked_swiss.league, name="Late Team")

    response = host_client.post(_url("entry_create", locked_swiss), {"team": late.pk})

    assert response.status_code == 302
    assert response.url == _url("entry_list", locked_swiss)
    entry = StageEntry.objects.get(stage=locked_swiss, team=late)
    assert entry.status == StageEntry.Status.ACTIVE
    ct = ContentType.objects.get_for_model(StageEntry)
    assert LogEntry.objects.filter(
        content_type=ct, object_pk=str(entry.pk), action=LogEntry.Action.CREATE
    ).exists()
    after = list(Match.objects.filter(stage=locked_swiss).values_list("pk", "status"))
    assert after == matches_before


def facet_a_late_team_may_get_the_bye(host_client, locked_swiss):
    # Round 1 was all draws: every team has a point but the late one, which ranks last.
    late = TeamFactory(league=locked_swiss.league, name="Late Team")
    host_client.post(_url("entry_create", locked_swiss), {"team": late.pk})

    round_2 = generate_fixtures(locked_swiss).round

    bye = round_2.matches.get(is_bye=True)
    assert bye.home_team_id == late.pk
    assert round_2.matches.filter(is_bye=False).count() == 2


def test_a_late_team_joins_a_locked_stage(host_client, locked_swiss, client, host):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_a_late_team_joins_a_locked_stage_without_touching_its_fixtures,
        facet_a_late_team_may_get_the_bye,
    )
