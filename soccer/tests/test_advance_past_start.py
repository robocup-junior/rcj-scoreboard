"""Filling a planned row whose start time has already passed (Q53 b): a notice, not a stop.

Advance, Generate fixtures and Generate next Swiss round share the check.
"""

import datetime as dt

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core.models import StageRound
from core.tests.factories import FieldFactory
from soccer.fixtures import generate_swiss_round, plan_fixtures
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.schedule import warnings as registry
from soccer.schedule.changes import change_schedule
from soccer.tests.factories import FieldAvailabilityFactory, make_soccer_stage
from soccer.tests.schedule_changes_helpers import change
from soccer.tests.scheduling_helpers import at, open_field, pending_match, slot_25
from soccer.tests.swiss_fixtures_helpers import _play
from tests.facets import run_facets

pytestmark = pytest.mark.django_db

PAST = "The start time has already passed."
MIN = dt.timedelta(minutes=1)


def _url(stage, name):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return reverse(name, kwargs={**kwargs, "pk": stage.pk})


def _advance(client, target, **data):
    return client.post(_url(target, "soccer:advance_confirm"), data)


def _planned(host_client, advanceable, tournament, *starts):
    """A planned 4-team bracket; its semi-finals get ``starts`` on a field, the final none."""
    target = advanceable()
    FieldAvailabilityFactory(
        field=FieldFactory(tournament=tournament),
        date=tournament.start_date,
        starts_at=dt.time(9, 0),
        ends_at=dt.time(17, 0),
    )
    resp = host_client.post(_url(target, "tournament:stage_plan_fixtures_confirm"))
    assert resp.status_code == 302
    semis = list(target.matches.order_by("sequence"))[: len(starts)]
    for match, start in zip(semis, starts, strict=True):
        match.scheduled_start = start
        match.field = tournament.fields.first()
        match.save()
    return target, semis


# clause: B-023.1
# clause: B-023.2
# clause: B-023.3
# clause: B-023.5
def facet_a_planned_row_in_the_past_gets_the_past_notice_which_confirming_advances_and_logs(
    host_client, advanceable, tournament
):
    now = timezone.now()
    target, (past, soon) = _planned(
        host_client, advanceable, tournament, now - dt.timedelta(hours=2), now + 10 * MIN
    )
    before = past.scheduled_start

    resp = _advance(host_client, target)

    assert resp.status_code == 200
    html = resp.content.decode()
    assert registry.sentence(registry.PAST_START) == PAST
    assert html.count(f"{past.code}: {PAST}") == 1
    assert html.count(PAST) == 1  # the row about to start gets the short-notice notice instead
    short = registry.sentence(registry.SHORT_NOTICE, minutes=30)
    assert f"{past.code}: {short}" not in html
    assert html.count(f"{soon.code}: {short}") == 1
    assert f"{soon.code}: {PAST}" not in html
    assert 'name="confirm_blocked"' in html  # amber, like the short-notice notice
    past.refresh_from_db()
    assert past.home_team_id is None  # nothing written before the confirmation

    resp = _advance(host_client, target, confirm_blocked="1", confirm_kinds=["short_notice"])

    assert resp.status_code == 302 and "advance/report/" in resp.url
    past.refresh_from_db()
    assert past.home_team.name == "Team1" and past.away_team.name == "Team4"
    assert past.scheduled_start == before
    entry = LogEntry.objects.get(
        content_type__model="match",
        object_pk=str(past.pk),
        changes__has_key="confirmed_short_notice",
    )
    assert entry.changes["confirmed_short_notice"] == ["", PAST]


# clause: B-023.4
def facet_moving_a_match_to_a_past_start_on_the_schedule_is_unchanged(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament, start=dt.time(8), end=dt.time(20))
    now = at(tournament, 12)
    match = pending_match(stage)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timezone, "now", lambda: now)
        change_schedule([change(match, field, at(tournament, 9))])  # no warning, no confirmation

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert not LogEntry.objects.filter(
        content_type__model="match",
        object_pk=str(match.pk),
        changes__has_key="confirmed_short_notice",
    ).exists()


def _in_the_past(row):
    row.scheduled_start = timezone.now() - dt.timedelta(hours=2)
    row.save()
    return row


def facet_generate_fixtures_shows_the_past_start_notice_and_generates_once_confirmed(
    host_client, league
):
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, entries=4, league=league, se_bracket_size=4, third_place_match=True
    )
    plan_single_elim(stage)
    semi = _in_the_past(stage.matches.order_by("sequence").first())
    url = _url(stage, "tournament:stage_generate_fixtures_confirm")
    fingerprint = host_client.get(url).context["plan"].preview.fingerprint

    html = host_client.post(url, {"fingerprint": fingerprint}).content.decode()

    assert html.count(f"{semi.code}: {PAST}") == 1
    assert "minutes from now" not in html
    assert not stage.matches.filter(home_team__isnull=False).exists()

    resp = host_client.post(
        url, {"fingerprint": fingerprint, "confirm_blocked": "1", "confirm_kinds": "short_notice"}
    )

    assert resp.status_code == 302
    semi.refresh_from_db()
    assert semi.home_team_id is not None


def facet_generate_next_swiss_round_shows_the_past_start_notice(host_client, league):
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, league=league, swiss_rounds=3)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    row = _in_the_past(
        Match.objects.filter(stage=stage, stage_round__index=2).order_by("sequence").first()
    )

    resp = host_client.post(
        _url(stage, "tournament:stage_next_round"),
        {"fingerprint": plan_fixtures(stage).fingerprint()},
    )

    html = resp.content.decode()
    assert html.count(f"{row.code}: {PAST}") == 1
    assert "minutes from now" not in html
    assert 'name="confirm_blocked"' in html
    assert not Match.objects.filter(
        stage=stage, stage_round__index=2, home_team__isnull=False
    ).exists()


def test_the_past_start_notice(client, host, host_client, advanceable, tournament, stage, league):
    """The past-start notice on Advance, Generate and the next Swiss round: one world per facet, each rolled back (run_facets)."""
    # ``stage`` takes its order from a sequence, which can hit ``advanceable``'s 1 and 2; later
    # stages of the league never get 0.
    stage.order = 0
    stage.save(update_fields=["order"])
    run_facets(
        locals(),
        facet_a_planned_row_in_the_past_gets_the_past_notice_which_confirming_advances_and_logs,
        facet_moving_a_match_to_a_past_start_on_the_schedule_is_unchanged,
        facet_generate_fixtures_shows_the_past_start_notice_and_generates_once_confirmed,
        facet_generate_next_swiss_round_shows_the_past_start_notice,
    )
