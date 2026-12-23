"""A team brought into a locked stage (ST-033) and the one-line Withdraw text (ST-035)."""

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import StageEntry
from core.tests.facet_runner import run_facets
from core.tests.factories import TeamFactory
from soccer.fixtures import generate_swiss_round
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import make_soccer_stage, report_match

pytestmark = pytest.mark.django_db

WITHDRAW_LINE = "Withdraw takes a team out of this stage; Re-activate undoes it."


def _url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"tournament:{name}", kwargs={**kwargs, **extra})


@pytest.fixture
def locked_swiss(league):
    """A Swiss stage of four teams whose round 1 is generated (team list locked) and drawn."""
    stage, _entries = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, league=league, swiss_rounds=3)
    for match in generate_swiss_round(stage).matches.filter(is_bye=False):
        report_match(match, 1, 1)
    assert stage.entries.filter(frozen_at__isnull=False).count() == 4
    return stage


def facet_add_team_is_offered_on_a_locked_stage(host_client, locked_swiss):
    body = host_client.get(_url("entry_list", locked_swiss)).content.decode()
    assert f'href="{_url("entry_create", locked_swiss)}">+ Add team</a>' in body
    assert "+ Add team</span>" not in body  # not the disabled button
    form = host_client.get(_url("entry_create", locked_swiss))
    assert form.status_code == 200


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


def facet_the_next_round_preview_includes_the_late_team(host_client, locked_swiss):
    late = TeamFactory(league=locked_swiss.league, name="Late Team")
    host_client.post(_url("entry_create", locked_swiss), {"team": late.pk})

    body = host_client.get(_url("stage_next_round_confirm", locked_swiss)).content.decode()

    assert "Late Team" in body


def facet_a_late_team_may_get_the_bye(host_client, locked_swiss):
    # Round 1 was all draws: every team has a point but the late one, which ranks last.
    late = TeamFactory(league=locked_swiss.league, name="Late Team")
    host_client.post(_url("entry_create", locked_swiss), {"team": late.pk})

    round_2 = generate_swiss_round(locked_swiss)

    bye = round_2.matches.get(is_bye=True)
    assert bye.home_team_id == late.pk
    assert round_2.matches.filter(is_bye=False).count() == 2


def test_a_late_team_joins_a_locked_stage(host_client, locked_swiss, client, host):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_add_team_is_offered_on_a_locked_stage,
        facet_a_late_team_joins_a_locked_stage_without_touching_its_fixtures,
        facet_the_next_round_preview_includes_the_late_team,
        facet_a_late_team_may_get_the_bye,
    )
