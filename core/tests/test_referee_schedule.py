"""Referee schedules: the partition helper, the per-referee and "my matches" pages, and home."""

import datetime

import pytest
from django.urls import reverse

from core.schedule import partition_assignments, referee_assignments_qs
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import Match, MatchReferee
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

HOME = reverse("core:home")


def at(month, day, hour=12, year=2027):
    return datetime.datetime(year, month, day, hour, tzinfo=datetime.UTC)


def match_in(tournament, scheduled_start, **fields):
    stage = StageFactory(league=LeagueFactory(tournament=tournament))
    return MatchFactory(stage=stage, scheduled_start=scheduled_start, **fields)


def assign(referee, scheduled_start, **fields):
    match = match_in(referee.tournament, scheduled_start, **fields)
    return MatchRefereeFactory(referee=referee, match=match)


def my_matches_url(tournament):
    return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})


def test_partition_splits_and_orders():
    ref = RefereeFactory()
    later = assign(ref, at(1, 2))
    sooner = assign(ref, at(1, 1))
    # MatchReferee.clean() rejects unscheduled or finished matches, so bypass it.
    unscheduled_match = match_in(ref.tournament, None)
    with unlogged_writes("test data: an assignment clean() would refuse"):
        [unscheduled] = MatchReferee.objects.bulk_create(
            [MatchReferee(match=unscheduled_match, referee=ref)]
        )
    done = assign(ref, at(1, 1, year=2025))
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=done.match_id).update(status=Match.Status.COMPLETED)

    upcoming, unplaced, past = partition_assignments(referee_assignments_qs([ref.pk]))
    assert [a.pk for a in upcoming] == [sooner.pk, later.pk]
    assert [a.pk for a in unplaced] == [unscheduled.pk]
    assert [a.pk for a in past] == [done.pk]


def test_referee_matches_page_visibility(client):
    public = TournamentFactory(is_public=True)
    ref = RefereeFactory(tournament=public)
    assign(ref, at(5, 1))
    url = reverse("tournament:referee_matches", kwargs={"slug": public.slug, "pk": ref.pk})
    # Not a public page (core.mixins.PUBLIC_PAGES): the public gets a 404, a linked referee opens it.
    assert client.get(url).status_code == 404
    client.force_login(RefereeFactory(tournament=public, person__user=UserFactory()).person.user)
    response = client.get(url)
    assert response.status_code == 200
    assert ref.person.last_name.encode() in response.content

    private_ref = RefereeFactory(tournament=TournamentFactory(is_public=False))
    for slug, pk in ((private_ref.tournament.slug, private_ref.pk), (public.slug, private_ref.pk)):
        url = reverse("tournament:referee_matches", kwargs={"slug": slug, "pk": pk})
        assert client.get(url).status_code == 404


def test_my_matches_resolves_logged_in_referee(client, public_tournament):
    user = UserFactory()
    ref = RefereeFactory(tournament=public_tournament, person__user=user)
    assign(ref, at(3, 1))
    client.force_login(user)
    response = client.get(my_matches_url(public_tournament))
    assert response.status_code == 200
    assert b"My matches" in response.content
    assert ref.person.last_name.encode() in response.content


def test_my_matches_table_sits_in_a_scrolling_wrapper(client, public_tournament):
    """U020: on a phone the table scrolls inside the page instead of widening the page."""
    user = UserFactory()
    ref = RefereeFactory(tournament=public_tournament, person__user=user)
    assign(ref, at(3, 1))
    client.force_login(user)
    html = client.get(my_matches_url(public_tournament)).content.decode()
    wrapper = html.index('<div class="table-responsive">')
    assert wrapper < html.index("<table") < html.index("</table>") < html.index("</div>", wrapper)


def test_my_matches_empty_state(client, public_tournament):
    user = UserFactory()
    RefereeFactory(tournament=public_tournament, person__user=user)
    client.force_login(user)
    page = client.get(my_matches_url(public_tournament)).content.decode()
    assert "No matches are assigned to you yet" in page


def test_my_matches_empty_state_says_everything_is_played(client, public_tournament):
    """W-20: nothing upcoming because the matches are played, not because none are assigned."""
    user = UserFactory()
    ref = RefereeFactory(tournament=public_tournament, person__user=user)
    done = assign(ref, at(1, 1, year=2025))
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=done.match_id).update(status=Match.Status.COMPLETED)
    client.force_login(user)
    page = client.get(my_matches_url(public_tournament)).content.decode()
    assert "all 1 match assigned to you is played" in page
    assert "No matches are assigned to you yet" not in page


def test_my_matches_access(client_for, client, tournament):
    # A private slug must answer like a missing one: 404, not a login redirect.
    assert_access(client_for, my_matches_url(tournament), anon=404)
    missing = reverse("tournament:my_matches", kwargs={"slug": "does-not-exist"})
    assert client.get(missing).status_code == 404
    tournament.is_public = True
    tournament.save()
    assert_access(client_for, my_matches_url(tournament), anon="login", viewer=404)


def test_my_matches_sidebar_link_only_for_referees(client, public_tournament):
    dashboard = reverse("tournament:dashboard", kwargs={"slug": public_tournament.slug})
    assert b"My matches" not in client.get(dashboard).content
    client.force_login(UserFactory())
    assert b"My matches" not in client.get(dashboard).content
    referee_user = UserFactory()
    RefereeFactory(tournament=public_tournament, person__user=referee_user)
    client.force_login(referee_user)
    assert b"My matches" in client.get(dashboard).content


def test_home_next_match_hidden_without_assignments(client):
    user = UserFactory()
    client.force_login(user)
    assert b"Your next match" not in client.get(HOME).content
    RefereeFactory(person__user=user)
    assert b"Your next match" not in client.get(HOME).content


def test_home_shows_the_soonest_match_of_all_tournaments_and_the_count(client):
    user = UserFactory()
    ref_a = RefereeFactory(person__user=user)
    ref_b = RefereeFactory(person__user=user)
    assign(ref_a, at(2, 1, hour=9))
    field = FieldFactory(tournament=ref_b.tournament)
    assign(ref_b, at(1, 1, hour=9), field=field)
    client.force_login(user)
    html = client.get(HOME).content.decode()
    assert "Your next match" in html
    assert f"2027-01-01 09:00 · {field.short_name}" in html
    assert "2027-02-01 09:00" not in html
    assert "2 upcoming matches" in html


def test_my_matches_shows_the_leagues_round_schedule(client, public_tournament):
    """D-W-20: besides the referee's own matches, each round's time span of the league."""
    from core.tests.factories import StageFactory as _Stage
    from soccer.models import STAGE_TYPE_SWISS
    from soccer.tests.factories import SoccerStageConfigFactory

    user = UserFactory()
    ref = RefereeFactory(tournament=public_tournament, person__user=user)
    league = LeagueFactory(tournament=public_tournament)
    stage = _Stage(league=league, stage_type=STAGE_TYPE_SWISS, name="Swiss")
    SoccerStageConfigFactory(stage=stage, swiss_rounds=2)
    from core.models import StageRound

    round1, round2 = (StageRound.objects.create(stage=stage, index=i) for i in (1, 2))
    ten = datetime.timedelta(minutes=10)
    mine = MatchFactory(stage=stage, stage_round=round1, scheduled_start=at(3, 1, 9), duration=ten)
    MatchFactory(stage=stage, stage_round=round1, scheduled_start=at(3, 1, 11), duration=ten)
    MatchFactory(stage=stage, stage_round=round2, scheduled_start=None)
    MatchFactory(
        stage=stage, stage_round=round2, scheduled_start=at(3, 2, 14), visibility="internal"
    )
    MatchRefereeFactory(referee=ref, match=mine)
    client.force_login(user)
    page = client.get(my_matches_url(public_tournament)).content.decode()
    assert "Round schedule" in page
    assert "2027-03-01 09:00 &ndash; 11:10" in page
    # Round 2 has only an unscheduled published match; the internal one stays hidden.
    assert "Round 2" in page and "to be scheduled" in page
    assert "2027-03-02" not in page
