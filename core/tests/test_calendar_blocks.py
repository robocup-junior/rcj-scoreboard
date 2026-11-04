"""Venue events from the calendar: prefilled form, coming back, who gets an edit link (#370 C2)."""

import datetime

import pytest
from django.urls import reverse

from core.models import TeamEvent
from core.tests.factories import LeagueFactory, make_event_block

pytestmark = pytest.mark.django_db

T = datetime.time


def cal(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    # These tests are about the classic renderer (the new page is tested in test_calendar_app.py).
    query = {"classic": 1, **query}
    return base + "?" + "&".join(f"{k}={v}" for k, v in query.items())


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
    base = reverse("tournament:team_event_create", kwargs={"slug": tournament.slug})
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def test_the_create_form_is_prefilled_from_the_picked_range(host_client, tournament):
    page = host_client.get(
        create_url(tournament, date=tournament.start_date, start="10:00", end="11:00", kind="info")
    )
    form = page.context["form"]
    starts, ends = form.initial["starts_at"], form.initial["ends_at"]
    assert (starts.date(), starts.strftime("%H:%M")) == (tournament.start_date, "10:00")
    assert ends.strftime("%H:%M") == "11:00"
    assert form.initial["kind"] == "info"


def test_saving_goes_back_to_the_calendar(host_client, tournament):
    back = reverse("tournament:calendar", kwargs={"slug": tournament.slug}) + "?view=day"
    response = host_client.post(
        create_url(tournament, next=back),
        {
            "name": "Photo",
            "starts_at": f"{tournament.start_date.isoformat()}T11:00",
            "ends_at": f"{tournament.start_date.isoformat()}T11:15",
            "kind": "info",
            "visibility": "internal",
            "grid_after": "",
        },
    )
    assert response.status_code == 302
    assert response["Location"] == back
    assert TeamEvent.objects.filter(name="Photo", kind="info", info_only=True).exists()


def test_a_foreign_next_is_ignored(host_client, tournament):
    block = make(tournament)
    url = reverse("tournament:team_event_delete", kwargs={"slug": tournament.slug, "pk": block.pk})
    response = host_client.post(url + "?next=https://evil.example/", {})
    assert response.status_code == 302
    assert "evil.example" not in response["Location"]


def test_the_calendar_links_blocks_the_caller_may_edit(client_for, tournament, league):
    other = LeagueFactory(tournament=tournament, abbrev="OTH", league_type="soccer")
    global_block = make(tournament, name="Global")
    own = make(tournament, name="Mine", league=league, starts_at=T(15), ends_at=T(15, 20))
    foreign = make(tournament, name="Theirs", league=other, starts_at=T(16), ends_at=T(16, 20))
    target = cal(tournament, view="day", date=tournament.start_date)

    def edit(block):
        return reverse(
            "tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": block.pk}
        )

    host = client_for("host").get(target).content.decode()
    assert all(edit(b) in host for b in (global_block, own, foreign))
    assert "Add an event" in host

    committee = client_for("soccer.committee").get(target).content.decode()
    assert edit(global_block) not in committee  # a whole-competition event is hosts only
    assert edit(own) in committee and edit(foreign) in committee  # any league: C-CAL-1
    scorer = client_for("soccer.scorekeeper").get(target).content.decode()
    assert not any(edit(b) in scorer for b in (global_block, own, foreign))
    assert "Add an event" not in scorer


def test_an_archived_tournament_offers_no_block_editing(host_client, tournament):
    block = make(tournament)
    tournament.is_archived = True
    tournament.save()
    html = host_client.get(cal(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "Add an event" not in html
    assert (
        reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": block.pk})
        not in html
    )
