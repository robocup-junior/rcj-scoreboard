"""Closing a referee's hours or adding a conflict under assigned matches names them and offers
to unassign (#382): the person page, and the "can't referee" column of the referee CSV import."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages

from core.models import PersonAvailability
from core.tests.person_page_helpers import assigned as assigned
from core.tests.person_page_helpers import person_page_data, person_url
from core.tests.referee_import_views_helpers import _confirm, _day, _stash_key, _upload
from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
)

pytestmark = pytest.mark.django_db


def _date(tournament, n=0):
    return tournament.start_date + datetime.timedelta(days=n)


def _close_day_0(client, assigned, **data):
    """Save the person page with day 0 unticked (the 10:00 match falls outside the hours)."""
    t, person = assigned.tournament, assigned.person
    post = person_page_data(
        person, available_days=[_date(t, 1).isoformat()], **{"confirm_availability": None, **data}
    )
    return client.post(person_url(t, person), post)


def _day_0_open(person, tournament):
    return person.availability.filter(starts_at__date=_date(tournament, 0)).exists()


def test_closing_hours_offers_to_unassign_and_unassigns_on_confirm(host_client, assigned):
    t, person, match = assigned.tournament, assigned.person, assigned.match
    version = match.version

    page = _close_day_0(host_client, assigned).content.decode()

    assert 'value="unassign"' in page and 'value="keep"' in page
    assert f'name="unassign_shown" value="{match.pk}"' in page

    response = _close_day_0(
        host_client, assigned, confirm_availability="unassign", unassign_shown=str(match.pk)
    )

    assert response.status_code == 302
    assert not _day_0_open(person, t)
    assert not MatchReferee.objects.filter(match=match).exists()
    assert Match.objects.get(pk=match.pk).version == version + 1
    assert (
        LogEntry.objects.get_for_model(MatchReferee).filter(action=LogEntry.Action.DELETE).exists()
    )
    shown = [str(m) for m in get_messages(response.wsgi_request)]
    assert any(match.code in m and "Unassigned" in m for m in shown), shown


def _match_on(assigned, day):
    t = assigned.tournament
    start = datetime.datetime.combine(
        _date(t, day), datetime.time(11), tzinfo=zoneinfo.ZoneInfo(t.timezone)
    )
    match = MatchFactory(
        stage=assigned.match.stage, scheduled_start=start, duration=datetime.timedelta(minutes=25)
    )
    MatchRefereeFactory(match=match, referee=assigned.referee)
    return match


def test_unassigning_leaves_matches_the_hours_still_cover(host_client, assigned):
    covered = _match_on(assigned, 1)

    response = _close_day_0(
        host_client,
        assigned,
        confirm_availability="unassign",
        unassign_shown=str(assigned.match.pk),
    )

    assert response.status_code == 302
    assert list(
        MatchReferee.objects.filter(referee=assigned.referee).values_list("match_id", flat=True)
    ) == [covered.pk]


def test_a_match_assigned_after_the_question_asks_again(host_client, assigned):
    late = _match_on(assigned, 0)

    response = _close_day_0(
        host_client,
        assigned,
        confirm_availability="unassign",
        unassign_shown=str(assigned.match.pk),
    )

    assert response.status_code == 400
    assert late.code in str(response.context["form"].errors["confirm_availability"])
    assert MatchReferee.objects.filter(referee=assigned.referee).count() == 2
    assert _day_0_open(assigned.person, assigned.tournament)


# --- the referee CSV import --------------------------------------------------------------


@pytest.fixture
def csv_conflict(tournament, stage):
    """Mia, assigned to an upcoming match inside her hours, and a file row adding its home
    team to her conflicts."""
    mia = RefereeFactory(
        tournament=tournament, person__first_name="Mia", person__last_name="Schulz"
    )
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(10), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=30)
    )
    MatchRefereeFactory(match=match, referee=mia)
    PersonAvailability.objects.create(
        person=mia.person,
        starts_at=start - datetime.timedelta(hours=1),
        ends_at=start + datetime.timedelta(hours=2),
    )
    row = (
        f'Mia,Schulz,yes,,{stage.league.abbrev},"{_day(tournament)} 09:00-12:00",'
        f"{match.home_team.name}"
    )
    return mia, match, row


def test_a_csv_team_conflict_is_listed_and_needs_the_unassign_tick(
    host_client, tournament, csv_conflict
):
    mia, match, row = csv_conflict

    preview = _upload(host_client, tournament, row).content.decode()

    assert "1 assigned referee would conflict with a team" in preview
    assert f"in {match.code}: can't referee {match.home_team.name}" in preview
    assert 'name="confirm_unassign"' in preview

    response = _confirm(host_client, tournament, confirm_overwrite="on")

    assert "Please confirm the unassignments before importing." in response.content.decode()
    assert f"in {match.code}: can't referee" in response.content.decode()
    assert mia.conflicts.count() == 0
    assert match.match_referees.filter(referee=mia).exists()
    assert _stash_key(tournament) in host_client.session  # ticking and retrying works

    _confirm(host_client, tournament, confirm_overwrite="on", confirm_unassign="on")

    assert list(mia.conflicts.values_list("team_id", flat=True)) == [match.home_team_id]
    assert not match.match_referees.exists()


def test_the_overwrite_reminder_keeps_the_unassign_list(host_client, tournament, csv_conflict):
    _mia, match, row = csv_conflict
    _upload(host_client, tournament, row)

    page = _confirm(host_client, tournament).content.decode()

    assert "Please confirm the overwrite before importing." in page
    assert f"in {match.code}: can't referee" in page


def test_a_csv_closing_hours_under_an_assigned_match_is_refused(
    host_client, tournament, csv_conflict
):
    mia, match, _row = csv_conflict
    row = f'Mia,Schulz,yes,,{match.stage.league.abbrev},"{_day(tournament)} 13:00-15:00",'

    preview = _upload(host_client, tournament, row)

    assert preview.context["has_errors"]
    assert f"Mia Schulz is assigned to {match.code}" in preview.content.decode()
    assert _stash_key(tournament) not in host_client.session
    assert match.match_referees.filter(referee=mia).exists()
