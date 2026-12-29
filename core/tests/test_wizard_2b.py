"""Setup wizard part 2b: breaks and ceremonies, stage placement, inspection, hand-ins, the
11-step list and the warnings (S4, S12, S14, S15, S25)."""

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


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    tournament.day_starts_at = datetime.time(8, 30)
    tournament.day_ends_at = datetime.time(17, 0)
    tournament.save()
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


def _at(tournament, key):
    wizard.go(tournament, wizard.Position(key))


def _local(tournament, moment):
    return moment.astimezone(zoneinfo.ZoneInfo(tournament.timezone))


# -- the step list --------------------------------------------------------------------------------


# -- breaks and ceremonies (S4, S12) --------------------------------------------------------------


def test_the_break_lines_are_offered_on_the_calendar_step_and_added_once(host_client, started):
    """Offered lines per discipline, added with the edited time and length, refused when bad,
    never made twice (also after a rename or a move)."""
    LeagueFactory(tournament=started, abbrev="SV", name="Soccer Vision", league_type="soccer")
    lines = {line.key: line for line in breaks_setup.lines(started)}
    assert "briefing-soccer" in lines and "briefing-rescue" not in lines
    assert lines["opening"].start == datetime.time(9, 30)  # day starts 08:30, so an hour on
    LeagueFactory(tournament=started, abbrev="RL", name="Rescue Line", league_type="rescue")
    page = _url("calendar", started)
    assert b"data-breaks-panel" not in host_client.get(page).content  # bar not on the step
    _at(started, "breaks")
    response = host_client.get(page)
    html = response.content.decode()
    assert "data-wizard-bar" in html and "Step 7 of 12: Breaks and ceremonies" in html
    assert "data-breaks-panel" in html
    assert 'data-compact="1"' in html  # the component, compact
    assert 'data-view-btn="list"' in html  # with the Calendar | List toggle
    assert 'name="minutes__award"' in html  # every line has an editable length
    labels = [line.label for line in response.context["breaks_lines"]]
    assert labels == [
        "Lunch",
        "Opening ceremony",
        "Award / closing ceremony",
        "Referee briefing (Rescue)",
        "Referee briefing (Soccer)",
    ]

    # A bad time, a ceremony that would cross midnight and a bad length add nothing.
    add = _url("setup_breaks_add", started)
    host_client.post(
        add, {"line": ["lunch", "opening"], "start__lunch": "12:00", "start__opening": "soon"}
    )
    host_client.post(add, {"line": ["award"], "start__award": "23:50"})
    host_client.post(add, {"line": ["lunch"], "minutes__lunch": "0"})
    assert not started.team_events.exists()

    started.end_date = started.start_date + datetime.timedelta(days=2)
    started.save()
    data = {
        "line": ["lunch", "opening", "award", "briefing-soccer"],
        "start__lunch": "12:30",
        "start__opening": "10:15",
        "start__award": "",
        "minutes__lunch": "45",
        "minutes__opening": "",
    }
    assert host_client.post(add, data).status_code == 302
    events = {}
    for event in started.team_events.order_by("starts_at"):
        events.setdefault(event.name, []).append(event)
    assert len(events["Lunch"]) == 3  # every day
    for lunch in events["Lunch"]:
        assert _local(started, lunch.starts_at).time() == datetime.time(12, 30)
        assert lunch.ends_at - lunch.starts_at == datetime.timedelta(minutes=45)
    assert events["Lunch"][0].kind == TeamEvent.Kind.LUNCH
    opening = events["Opening ceremony"][0]
    assert _local(started, opening.starts_at).time() == datetime.time(10, 15)
    assert _local(started, opening.starts_at).date() == started.start_date
    assert opening.ends_at - opening.starts_at == datetime.timedelta(minutes=30)  # the suggestion
    closing = events["Award / closing ceremony"][0]
    assert _local(started, closing.starts_at).date() == started.end_date
    assert _local(started, closing.starts_at).time() == datetime.time(15, 0)
    assert opening.is_competition_wide and opening.kind == TeamEvent.Kind.CEREMONY
    # A briefing is for one discipline and starts as a draft.
    briefing = started.team_events.get(kind=TeamEvent.Kind.BRIEFING)
    assert briefing.discipline_list == ["soccer"] and briefing.is_draft
    assert _local(started, briefing.starts_at).time() == datetime.time(8, 0)  # half an hour before

    # Adding again never duplicates; V5-17: a re-run matches the events this step made by their
    # tag, not only by name.
    count = started.team_events.count()
    host_client.post(add, {**data, "start__opening": "11:00"})
    assert started.team_events.count() == count
    opening.name = "Welcome"
    opening.save()
    lunch = events["Lunch"][0]
    lunch.starts_at += datetime.timedelta(days=1)
    lunch.ends_at += datetime.timedelta(days=1)
    lunch.save()
    host_client.post(add, data)
    assert started.team_events.count() == count
    assert not started.team_events.filter(name="Opening ceremony").exists()


# -- stage plans -----------------------------------------------------------------------------------


# -- inspection (S15) ------------------------------------------------------------------------------


# -- hand-in documents (S15) -----------------------------------------------------------------------


# -- review fixes (V5-9, V5-10, V5-11) ---------------------------------------------------------------


def test_a_refused_rename_and_suggested_reminders_show_as_unsaved(host_client, started):
    """Slow: a refused field save and two reminder posts."""

    from core.tests.factories import FieldFactory

    _at(started, "fields")
    table = FieldFactory(tournament=started, name="Table 1", short_name="T1")
    response = host_client.post(
        _url("locations", started),
        {"action": "save", "pk": table.pk, "name": "Pitch", "table_type": "other"},
    )
    assert response.status_code == 400
    panel = response.context["panel_data"]["panel"]
    assert "must contain a number" in panel["error"]
    assert panel["values"]["name"] == "Pitch"  # what was typed stays
    html = response.content.decode()
    assert html.index("data-loc-save") < html.index("data-loc-delete")

    _at(started, "remind")
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "data-wizard-unsaved" in html[html.index("reminders-title") :][:400]
    host_client.post(
        _url("notification_reminders", started),
        {"offsets_match__value": ["10"], "offsets_match__unit": ["minutes"]},
    )
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "data-wizard-unsaved" not in html[html.index("reminders-title") :][:400]
