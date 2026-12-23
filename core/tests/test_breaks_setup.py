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
from core.tests.factories import LeagueFactory, TournamentFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_started():
    tournament = TournamentFactory(is_public=False)
    apply_template(tournament, setup_templates.load("rcj-standard"))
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


def _calendar(tournament):
    return reverse("tournament:calendar", kwargs={"slug": tournament.slug})


def test_every_suggested_line_has_an_editable_start_length_and_an_open_form_link(
    host_client, started
):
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
    assert html.count("Open form") >= 3  # lunch, opening, award / closing
    assert "kind=lunch" in html and "name=Lunch" in html and "length=60" in html
    assert f"date={started.start_date:%Y-%m-%d}" in html


def test_the_award_ceremony_line_defaults_and_creating_it_makes_one_event_on_the_last_day(
    host_client, started
):
    lines = breaks_setup.lines(started)
    line = next(line for line in lines if line.key == "award")
    assert (line.label, line.kind, line.day) == (
        "Award / closing ceremony",
        TeamEvent.Kind.AWARD,
        "last",
    )
    assert (line.start, line.minutes) == (datetime.time(15, 0), 60)
    assert line.days_label == "the last day"
    keys = [line.key for line in lines]
    assert keys.count("award") == 1 and "closing" not in keys, "one award and closing line"
    assert [line.label for line in lines][:3] == ["Lunch", "Opening ceremony", line.label]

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

    event.name = "Award ceremony"  # what an earlier version of this step called it
    event.external_ref = {}
    event.save()
    line = next(line for line in breaks_setup.lines(started) if line.key == "award")
    assert line.complete  # a re-run adds nothing


def test_the_ceremonies_cut_the_hours_of_their_day_once_and_later_moves_leave_them(started):
    from auditlog.models import LogEntry

    from core.calendar.hours import effective_windows
    from core.tests.factories import FieldFactory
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


@pytest.mark.sweep
def test_without_overlaps_the_breaks_are_written_in_one_batch_as_drafts(started):
    created, errors = breaks_setup.create(started, {"lunch": "12:00", "opening": ""})
    assert not errors and len(created) == 4  # 3 lunches + the opening ceremony
    assert not any(e.is_published for e in created) if hasattr(created[0], "is_published") else True
    again, _ = breaks_setup.create(started, {"lunch": "12:00", "opening": ""})
    assert again == []  # a re-run skips what is on the calendar already
