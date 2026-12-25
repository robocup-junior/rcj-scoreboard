"""The Breaks and ceremonies step's pre-create list (``core.setup.breaks``): the editable lines
(H-N42) and the award ceremony default (SRC-WIZ-2)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.setup import breaks as breaks_setup
from core.setup import wizard
from core.setup.apply_template import apply_template
from core.tests.factories import LeagueFactory, TournamentFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_started():
    tournament = TournamentFactory(is_public=False)
    apply_template(tournament)
    tournament.day_starts_at = datetime.time(8, 30)
    tournament.day_ends_at = datetime.time(17, 0)
    tournament.end_date = tournament.start_date + datetime.timedelta(days=2)
    tournament.save()
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position("breaks"))
    return tournament


world = module_world(build_started)


@pytest.fixture
def tournament(world):
    return world


@pytest.fixture
def started(tournament):
    return tournament


def test_the_ceremonies_cut_the_hours_of_their_day_once_and_later_moves_leave_them(started):
    from auditlog.models import LogEntry

    from core.tests.factories import FieldFactory
    from core.tests.hours_helpers import effective_windows
    from soccer.models import FieldAvailability, FieldHoursDay

    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    table = FieldFactory(tournament=started, name="Table 1")
    other = FieldFactory(tournament=started, name="Table 2")
    # A table whose last day has rows only after the ceremony and no mark: the cut empties the
    # day and marks it, so it stays closed instead of falling back to the default hours.
    rows_only = FieldFactory(tournament=started, name="Table 3")
    first = started.start_date
    second = first + datetime.timedelta(days=1)
    last = started.end_date
    T = datetime.time
    FieldAvailability.objects.create(field=rows_only, date=last, starts_at=T(16), ends_at=T(17))
    before_entries = LogEntry.objects.count()
    created, errors = breaks_setup.create(started, {"award": "15:00", "opening": "09:30"})
    assert not errors and len(created) == 2
    for field in (table, other):
        assert effective_windows(field, last) == [(T(8, 30), T(15, 0))]
        assert effective_windows(field, first) == [(T(10, 0), T(17, 0))]  # opening: 09:30 + 30 min
        assert effective_windows(field, second) == [(T(8, 30), T(17, 0))]  # other days follow
        assert FieldHoursDay.objects.filter(field=field, date=last).exists()
        assert not FieldHoursDay.objects.filter(field=field, date=second).exists()
    assert FieldHoursDay.objects.filter(field=rows_only, date=last).exists()
    assert effective_windows(rows_only, last) == []
    assert LogEntry.objects.count() > before_entries  # the rows and marks are logged
    # Moving the ceremony later leaves the hours as they are.
    event = next(e for e in created if e.kind == TeamEvent.Kind.AWARD)
    event.starts_at += datetime.timedelta(hours=1)
    event.ends_at += datetime.timedelta(hours=1)
    event.save()
    assert effective_windows(table, last) == [(T(8, 30), T(15, 0))]
    assert FieldAvailability.objects.filter(field=table, date=last).count() == 1


def test_a_lunch_over_an_avoid_period_warns_and_writes_nothing_until_add_anyway(
    host_client, started
):
    from core.team_events.service import TeamEventNeedsConfirmation

    day = started.start_date
    tz = zoneinfo.ZoneInfo(started.timezone)
    TeamEvent.objects.create(
        tournament=started,
        name="Blocked slot",
        kind=TeamEvent.Kind.BLOCKED,
        starts_at=datetime.datetime.combine(day, datetime.time(12, 0), tzinfo=tz),
        ends_at=datetime.datetime.combine(day, datetime.time(13, 0), tzinfo=tz),
        scheduling="avoid",
    )
    before = TeamEvent.objects.count()
    with pytest.raises(TeamEventNeedsConfirmation):
        breaks_setup.create(started, {"lunch": "12:00"})
    assert TeamEvent.objects.count() == before
    url = reverse("tournament:setup_breaks_add", kwargs={"slug": started.slug})
    page = host_client.post(url, {"line": ["lunch"], "start__lunch": "12:00"})
    html = page.content.decode()
    assert page.status_code == 200 and "Add them anyway" in html and "Avoid period" in html
    assert TeamEvent.objects.count() == before
    done = host_client.post(
        url, {"line": ["lunch"], "start__lunch": "12:00", "confirm_overlaps": "1"}
    )
    assert done.status_code == 302
    assert TeamEvent.objects.filter(name="Lunch").count() == 3  # one per day, drafts
    assert all(
        e.external_ref["setup_line"]["line"] == "lunch"
        for e in TeamEvent.objects.filter(name="Lunch")
    )
