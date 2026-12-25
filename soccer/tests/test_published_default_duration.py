"""A published schedule keeps the duration that people were shown."""

import datetime as dt

import pytest

from core.publish.bar import match_changes
from core.publish.state import CHANGED, PUBLISHED
from soccer.models import Match
from soccer.models.schedule import LeagueScheduleOverrides
from soccer.publish import matches as publishing
from soccer.publish.snapshot import published_view
from soccer.schedule.rounds import _span
from soccer.schedule.timing import effective_match_duration
from soccer.stages.summary import fixture_summaries
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def make_match(duration=None):
    match = MatchFactory(scheduled_start=dt.datetime(2027, 5, 1, 9, tzinfo=dt.UTC))
    match.duration = duration
    match.save(update_fields=["duration"])
    return match


def set_default(match, level, minutes):
    league = match.stage.league
    if level == "league":
        override, _ = LeagueScheduleOverrides.objects.get_or_create(league=league)
        override.match_duration = dt.timedelta(minutes=minutes)
        override.save(update_fields=["match_duration"])
    else:
        template = league.tournament.schedule_template
        template.default_match_duration = dt.timedelta(minutes=minutes)
        template.save(update_fields=["default_match_duration"])


def publish(match):
    publishing.set_visibility(match.stage.league.tournament, [match.pk], publishing.PUBLISH)


def facet_default_changes_wait_for_publication_and_an_explicit_duration_is_unaffected():
    for level in ("league", "tournament"):
        match = make_match()
        set_default(match, level, 40)
        publish(match)
        set_default(match, level, 55)
        match = Match.objects.select_related("stage__league__tournament").get(pk=match.pk)
        old_view = published_view([match])[0]
        assert effective_match_duration(old_view) == dt.timedelta(minutes=40)
        assert match.publish_state == CHANGED and match.unpublished_changes == ["duration"]
        assert match_changes(match.stage.league.tournament, [match.stage.league_id])[0] == {
            match.stage_id: 1
        }
        assert fixture_summaries([match.stage])[match.stage_id].changed_count == 1
        publish(match)
        match.refresh_from_db()
        assert match.publish_state == PUBLISHED
        assert effective_match_duration(published_view([match])[0]) == dt.timedelta(minutes=55)

        explicit = make_match(dt.timedelta(minutes=25))
        set_default(explicit, level, 40)
        publish(explicit)
        set_default(explicit, level, 55)
        explicit = Match.objects.select_related("stage__league__tournament").get(pk=explicit.pk)
        assert explicit.publish_state == PUBLISHED
        assert effective_match_duration(published_view([explicit])[0]) == dt.timedelta(minutes=25)
        assert match_changes(explicit.stage.league.tournament, [explicit.stage.league_id])[0] == {}
        assert fixture_summaries([explicit.stage])[explicit.stage_id].changed_count == 0


def facet_round_end_includes_the_default_duration_and_a_legacy_snapshot_keeps_legacy_behavior():
    match = make_match()
    set_default(match, "tournament", 40)
    match = Match.objects.select_related("stage__league__tournament").get(pk=match.pk)
    assert _span(match.stage, "Round", [match]).end == match.scheduled_start + dt.timedelta(
        minutes=40
    )

    publish(match)
    match.refresh_from_db()
    snapshot = match.published_snapshot
    snapshot.pop("effective_duration")
    with unlogged_writes("test a snapshot written before effective duration was stored"):
        Match.objects.filter(pk=match.pk).update(published_snapshot=snapshot)
    match.refresh_from_db()
    assert match.publish_state == PUBLISHED
    assert match_changes(match.stage.league.tournament, [match.stage.league_id])[0] == {}


def test_the_published_default_duration():
    """A published schedule keeps its duration: one match per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_default_changes_wait_for_publication_and_an_explicit_duration_is_unaffected,
        facet_round_end_includes_the_default_duration_and_a_legacy_snapshot_keeps_legacy_behavior,
    )
