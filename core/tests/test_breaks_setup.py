"""The Breaks and ceremonies step's pre-create list (``core.breaks_setup``): the editable lines
(H-N42) and the award ceremony default (SRC-WIZ-2)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core import breaks_setup, setup_templates, wizard
from core.models import TeamEvent
from core.setup_apply import apply_template
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    tournament.day_starts_at = datetime.time(8, 30)
    tournament.day_ends_at = datetime.time(17, 0)
    tournament.end_date = tournament.start_date + datetime.timedelta(days=2)
    tournament.save()
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position("breaks"))
    return tournament


def _calendar(tournament):
    return reverse("tournament:calendar", kwargs={"slug": tournament.slug})


def test_every_suggested_line_has_an_editable_start_and_length(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    LeagueFactory(tournament=started, abbrev="RL", league_type="rescue")
    response = host_client.get(_calendar(started))
    html = response.content.decode()
    lines = response.context["breaks_lines"]
    assert len(lines) >= 5
    for line in lines:
        assert f'name="start__{line.key}"' in html, line.key
        assert f'name="minutes__{line.key}"' in html, line.key
        assert f'value="{line.key}"' in html, line.key


def test_the_award_ceremony_line_defaults(started):
    line = next(line for line in breaks_setup.lines(started) if line.key == "award")
    assert (line.label, line.kind, line.day) == (
        "Award ceremony",
        TeamEvent.Kind.AWARD,
        "last",
    )
    assert (line.start, line.minutes) == (datetime.time(15, 0), 60)
    assert line.days_label == "the last day"


def test_creating_the_award_line_makes_one_event_on_the_last_day(host_client, started):
    response = host_client.post(
        reverse("tournament:setup_breaks_add", kwargs={"slug": started.slug}),
        {"line": ["award"], "start__award": "15:00", "minutes__award": "60"},
    )
    assert response.status_code == 302
    event = started.team_events.get()
    tz = zoneinfo.ZoneInfo(started.timezone)
    assert event.kind == TeamEvent.Kind.AWARD and event.name == "Award ceremony"
    assert event.starts_at.astimezone(tz).date() == started.end_date
    assert event.starts_at.astimezone(tz).time() == datetime.time(15, 0)
    assert event.ends_at - event.starts_at == datetime.timedelta(minutes=60)


def test_the_award_ceremony_cuts_the_last_days_hours_once_and_later_moves_leave_them(started):
    from auditlog.models import LogEntry

    from core.hours import effective_windows
    from core.tests.factories import FieldFactory
    from soccer.models import FieldAvailability, FieldHoursDay

    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    table = FieldFactory(tournament=started, name="Table 1")
    other = FieldFactory(tournament=started, name="Table 2")
    last = started.end_date
    first = started.start_date
    T = datetime.time
    before_entries = LogEntry.objects.count()
    created, errors = breaks_setup.create(started, {"award": "15:00"})
    assert not errors and len(created) == 1
    for field in (table, other):
        assert effective_windows(field, last) == [(T(8, 30), T(15, 0))]
        assert effective_windows(field, first) == [(T(8, 30), T(17, 0))]  # other days follow
        assert FieldHoursDay.objects.filter(field=field, date=last).exists()
        assert not FieldHoursDay.objects.filter(field=field, date=first).exists()
    assert LogEntry.objects.count() > before_entries  # the rows and marks are logged
    # Moving the ceremony later leaves the hours as they are.
    event = created[0]
    event.starts_at += datetime.timedelta(hours=1)
    event.ends_at += datetime.timedelta(hours=1)
    event.save()
    assert effective_windows(table, last) == [(T(8, 30), T(15, 0))]
    assert FieldAvailability.objects.filter(field=table, date=last).count() == 1
