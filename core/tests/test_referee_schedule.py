"""Public per-referee schedule view + partition helper."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.schedule import partition_assignments, referee_assignments_qs
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
)

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _at(y, mo, d, h=12):
    return datetime.datetime(y, mo, d, h, tzinfo=TZ)


def _matches_url(t, referee):
    return reverse("tournament:referee_matches", kwargs={"slug": t.slug, "pk": referee.pk})


def _match_in(tournament, scheduled_start):
    """Build a SCHEDULED Match inside the given tournament."""
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    return MatchFactory(stage=stage, scheduled_start=scheduled_start)


def test_partition_splits_and_orders():
    ref = RefereeFactory()
    t = ref.tournament

    later = MatchRefereeFactory(referee=ref, match=_match_in(t, _at(2027, 1, 2)))
    sooner = MatchRefereeFactory(referee=ref, match=_match_in(t, _at(2027, 1, 1)))
    # MatchReferee.clean() rejects scheduled_start=None; use bulk_create to
    # bypass save() and insert the unscheduled assignment directly.
    unscheduled_match = _match_in(t, None)
    [unscheduled] = MatchReferee.objects.bulk_create(
        [MatchReferee(match=unscheduled_match, referee=ref)]
    )
    unscheduled.refresh_from_db()
    # MatchReferee.clean() requires scheduled_start to be set, so we create
    # the assignment while the match is SCHEDULED, then flip to COMPLETED via
    # .update() which bypasses clean().
    done_mr = MatchRefereeFactory(referee=ref, match=_match_in(t, _at(2025, 1, 1)))
    Match.objects.filter(pk=done_mr.match_id).update(status=Match.Status.COMPLETED)
    # Re-fetch so the in-memory object reflects the new status.
    done_mr.refresh_from_db()

    qs = referee_assignments_qs([ref.pk])
    upcoming, unsch, past = partition_assignments(qs)
    assert [a.pk for a in upcoming] == [sooner.pk, later.pk]
    assert [a.pk for a in unsch] == [unscheduled.pk]
    assert [a.pk for a in past] == [done_mr.pk]


def test_public_view_visible_for_public_tournament_to_anon(client):
    t = TournamentFactory(is_public=True)
    ref = RefereeFactory(tournament=t)
    MatchRefereeFactory(referee=ref, match=_match_in(t, _at(2027, 5, 1)))
    resp = client.get(_matches_url(t, ref))
    assert resp.status_code == 200
    assert ref.last_name.encode() in resp.content


def test_public_view_404_for_private_tournament_to_anon(client):
    t = TournamentFactory(is_public=False)
    ref = RefereeFactory(tournament=t)
    resp = client.get(_matches_url(t, ref))
    assert resp.status_code == 404


def test_referee_pk_scoped_to_tournament_slug(client):
    public = TournamentFactory(is_public=True)
    other = TournamentFactory(is_public=True)
    ref = RefereeFactory(tournament=other)
    # ref belongs to `other`, requested under `public`'s slug -> 404
    resp = client.get(_matches_url(public, ref))
    assert resp.status_code == 404
