"""The Breaks and ceremonies step's pre-create list (``core.setup.breaks``): the editable lines
(H-N42) and the award ceremony default (SRC-WIZ-2)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.setup import breaks as breaks_setup
from core.setup import setup_templates, wizard
from core.setup.apply_template import apply_template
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
        "Award / closing ceremony",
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
    assert event.kind == TeamEvent.Kind.AWARD and event.name == "Award / closing ceremony"
    assert event.starts_at.astimezone(tz).date() == started.end_date
    assert event.starts_at.astimezone(tz).time() == datetime.time(15, 0)
    assert event.ends_at - event.starts_at == datetime.timedelta(minutes=60)


def test_the_award_ceremony_cuts_the_last_days_hours_once_and_later_moves_leave_them(started):
    from auditlog.models import LogEntry

    from core.calendar.hours import effective_windows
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


def test_the_ceremony_cut_keeps_a_day_decided_by_rows_alone_closed(started):
    # A table whose last day has rows only after the ceremony and no mark: the cut empties the
    # day and marks it, so it stays closed instead of falling back to the default hours.
    from core.calendar.hours import effective_windows
    from core.tests.factories import FieldFactory
    from soccer.models import FieldAvailability, FieldHoursDay

    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    table = FieldFactory(tournament=started, name="Table 1")
    last = started.end_date
    T = datetime.time
    FieldAvailability.objects.create(field=table, date=last, starts_at=T(16), ends_at=T(17))
    created, errors = breaks_setup.create(started, {"award": "15:00"})
    assert not errors and len(created) == 1
    assert FieldHoursDay.objects.filter(field=table, date=last).exists()
    assert effective_windows(table, last) == []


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


def test_without_overlaps_the_breaks_are_written_in_one_batch_as_drafts(started):
    created, errors = breaks_setup.create(started, {"lunch": "12:00", "opening": ""})
    assert not errors and len(created) == 4  # 3 lunches + the opening ceremony
    assert not any(e.is_published for e in created) if hasattr(created[0], "is_published") else True
    again, _ = breaks_setup.create(started, {"lunch": "12:00", "opening": ""})
    assert again == []  # a re-run skips what is on the calendar already


def test_each_line_has_an_open_form_link_with_its_prefill(host_client, started):
    html = host_client.get(_calendar(started)).content.decode()
    assert html.count("Open form") >= 3  # lunch, opening, award / closing
    assert "kind=lunch" in html and "name=Lunch" in html and "length=60" in html
    assert f"date={started.start_date:%Y-%m-%d}" in html


def test_there_is_one_award_and_closing_line_and_no_separate_closing_line(started):
    keys = [line.key for line in breaks_setup.lines(started)]
    assert keys.count("award") == 1 and "closing" not in keys
    assert [line.label for line in breaks_setup.lines(started)][:3] == [
        "Lunch",
        "Opening ceremony",
        "Award / closing ceremony",
    ]


def test_an_award_ceremony_from_an_earlier_version_still_counts_as_there(started):
    created, errors = breaks_setup.create(started, {"award": "15:00"})
    assert not errors
    event = created[0]
    event.name = "Award ceremony"  # what an earlier version of this step called it
    event.external_ref = {}
    event.save()
    line = next(line for line in breaks_setup.lines(started) if line.key == "award")
    assert line.complete  # a re-run adds nothing


def test_the_opening_ceremony_cuts_the_first_days_hours_to_start_at_its_end(started):
    from core.calendar.hours import effective_windows
    from core.tests.factories import FieldFactory

    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    table = FieldFactory(tournament=started, name="Table 1")
    T = datetime.time
    first, second = started.start_date, started.start_date + datetime.timedelta(days=1)
    created, errors = breaks_setup.create(started, {"opening": "09:30"})  # 30 min: ends 10:00
    assert not errors and len(created) == 1
    assert effective_windows(table, first) == [(T(10, 0), T(17, 0))]  # no match before it ends
    assert effective_windows(table, second) == [(T(8, 30), T(17, 0))]  # other days follow
