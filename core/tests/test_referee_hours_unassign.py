"""Closing a referee's hours or adding a conflict under assigned matches names them and offers
to unassign (#382): the person page, and the "can't referee" column of the referee CSV import."""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages

from core.tests.person_page_helpers import assigned as assigned
from core.tests.person_page_helpers import person_page_data, person_url
from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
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


def test_closing_hours_asks_then_unassigns_only_what_the_hours_no_longer_cover(
    host_client, assigned
):
    t, person, match = assigned.tournament, assigned.person, assigned.match
    version = match.version
    covered = _match_on(assigned, 1)

    page = _close_day_0(host_client, assigned).content.decode()

    assert 'value="unassign"' in page and 'value="keep"' in page
    assert f'name="unassign_shown" value="{match.pk}"' in page

    # A match assigned after the question asks again.
    late = _match_on(assigned, 0)
    response = _close_day_0(
        host_client, assigned, confirm_availability="unassign", unassign_shown=str(match.pk)
    )
    assert response.status_code == 400
    assert late.code in str(response.context["form"].errors["confirm_availability"])
    assert MatchReferee.objects.filter(referee=assigned.referee).count() == 3
    assert _day_0_open(person, t)
    MatchReferee.objects.filter(match=late).delete()

    response = _close_day_0(
        host_client, assigned, confirm_availability="unassign", unassign_shown=str(match.pk)
    )

    assert response.status_code == 302
    assert not _day_0_open(person, t)
    assert not MatchReferee.objects.filter(match=match).exists()
    # Matches the hours still cover keep their referee.
    assert list(
        MatchReferee.objects.filter(referee=assigned.referee).values_list("match_id", flat=True)
    ) == [covered.pk]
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


# --- the referee CSV import --------------------------------------------------------------
