"""Venue events from the calendar: prefilled form, coming back, who gets an edit link (#370 C2)."""

import datetime

import pytest

from core.models import TeamEvent
from core.tests.factories import LeagueFactory, make_event_block
from tests.helpers import as_add_events, change, url

pytestmark = pytest.mark.django_db

T = datetime.time


def data(client, tournament):
    """The calendar page's data, as the caller's page gets it."""
    return client.get(url("calendar_data", tournament)).json()


def links(got):
    return {e["url"] for e in got["events"]}


def make(tournament, **kwargs):
    defaults = {
        "name": "Photo",
        "date": tournament.start_date,
        "starts_at": T(14),
        "ends_at": T(14, 20),
        "kind": "blocked",
        "grid_after": "restart",
    }
    return make_event_block(tournament=tournament, **{**defaults, **kwargs})


def create_url(tournament, **query):
    return url("team_event_create", tournament, query=query)


def test_the_create_form_is_prefilled_and_saving_goes_back_to_the_calendar(host_client, tournament):
    from core.tests.factories import FieldFactory

    day = tournament.start_date.isoformat()
    page = host_client.get(
        create_url(tournament, date=day, start="10:00", end="11:00", kind="info")
    )
    form = page.context["form"]
    assert form.initial["length"] == 60 and form.initial["categories"] == ["info"]
    assert page.context["prefill"] == {"day": day, "start": "10:00"}
    assert f'data-prefill-day="{day}"' in page.content.decode()

    # A drag on a table prefills exactly that table.
    table = FieldFactory(tournament=tournament)
    page = host_client.get(
        create_url(tournament, date=day, start="14:00", end="14:30", tables=table.pk)
    )
    assert page.context["form"].initial["tables"] == [str(table.pk)]
    assert page.context["form"].initial["length"] == 30

    # Saving goes back to the calendar.
    back = url("calendar", tournament, query={"view": "day"})
    response = host_client.post(
        create_url(tournament, next=back),
        as_add_events(
            {
                "name": "Photo",
                "starts_at": f"{day}T11:00",
                "ends_at": f"{day}T11:15",
                "kind": "info",
                "grid_after": "",
                "disciplines": ["soccer"],
            }
        ),
    )
    assert response.status_code == 302
    assert response["Location"] == back
    assert TeamEvent.objects.filter(name="Photo", kind="info", scheduling="info").exists()

    # A foreign next is ignored.
    block = make(tournament)
    page_url = url("team_event_delete", tournament, block)
    response = host_client.post(page_url + "?next=https://evil.example/", {})
    assert response.status_code == 302
    assert "evil.example" not in response["Location"]

    # An archived tournament offers no block editing.
    other = make(tournament, name="Other", starts_at=T(15), ends_at=T(15, 20))
    change(tournament, is_archived=True)
    got = data(host_client, tournament)
    assert not got["canAdd"]
    edit = url("team_event_edit", tournament, other)
    assert edit not in links(got)


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_the_calendar_links_blocks_the_caller_may_edit(
    client_for, schedule_viewer_for, tournament, league
):
    other = LeagueFactory(tournament=tournament, abbrev="OTH", league_type="soccer")
    global_block = make(tournament, name="Global")
    own = make(tournament, name="Mine", league=league, starts_at=T(15), ends_at=T(15, 20))
    foreign = make(tournament, name="Theirs", league=other, starts_at=T(16), ends_at=T(16, 20))

    def edit(block):
        return url("team_event_edit", tournament, block)

    host = data(client_for("host"), tournament)
    assert all(edit(b) in links(host) for b in (global_block, own, foreign))
    assert host["canAdd"]

    committee = links(data(client_for("soccer.committee"), tournament))
    assert edit(global_block) not in committee  # a whole-competition event is hosts only
    assert edit(own) in committee and edit(foreign) in committee  # any league: C-CAL-1
    scorer = data(schedule_viewer_for(tournament), tournament)
    assert not any(edit(b) in links(scorer) for b in (global_block, own, foreign))
    assert not scorer["canAdd"]
