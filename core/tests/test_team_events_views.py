"""Team events: the host list, the editor, the series generator, publish, who may edit what (#435)."""

import datetime
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.fields.locations import room
from core.models import TeamEvent
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import (
    as_add_events,
    as_edit_event,
    legacy_audience,
    publish_items,
    publish_keys,
)

pytestmark = pytest.mark.django_db


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def stamp(tournament, hour, minute=0):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return datetime.datetime.combine(tournament.start_date, datetime.time(hour, minute), tzinfo=tz)


def local(tournament, hour, minute=0):
    return f"{tournament.start_date.isoformat()}T{hour:02d}:{minute:02d}"


def payload(tournament, **extra):
    return legacy_audience(
        {
            "name": "Interview",
            "kind": "interview",
            "starts_at": local(tournament, 10),
            "ends_at": local(tournament, 10, 15),
            "tables": [room(tournament, "Room B").pk],
            "field": "",
            "staff": "",
            "status": "scheduled",
            **extra,
        }
    )


def event(tournament, *, teams=(), leagues=(), **fields):
    defaults = {
        "name": "Interview",
        "starts_at": stamp(tournament, 10),
        "ends_at": stamp(tournament, 10, 15),
    }
    where = fields.pop("room", "Room B")
    row = TeamEvent.objects.create(tournament=tournament, **{**defaults, **fields})
    if where:
        row.fields.set([room(tournament, where)])
    row.teams.set(teams)
    row.leagues.set(leagues)
    return row


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Alpha")


@pytest.fixture
def soccer_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SOC")


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")


# --- host flow -------------------------------------------------------------------------


def test_host_creates_edits_cancels_reinstates_and_deletes(host_client, tournament, league, team):
    """One world for the whole host flow: the form's checks, every kind of save, then the
    event's life (edit, cancel, reinstate, delete) and its audit trail."""
    create = url("team_event_create", tournament)
    bad = payload(tournament, ends_at=local(tournament, 9), teams=[team.pk])
    response = host_client.post(create, as_add_events(bad))
    assert response.status_code == 400 and b"must end after it starts" in response.content
    foreign = RefereeFactory()
    response = host_client.post(
        create, as_add_events(payload(tournament, teams=[team.pk], staff_referees=[foreign.pk]))
    )
    assert response.status_code == 400, "a referee of another tournament is not a choice"
    assert not TeamEvent.objects.exists()

    event(tournament, teams=[team], name="Presentation", room="Room C")
    referee = RefereeFactory(tournament=tournament)
    full = payload(
        tournament,
        leagues=[league.pk],
        teams=[team.pk],
        staff_referees=[referee.pk],
        staff="Jury 2",
        public="on",
        public_present="1",
    )
    response = host_client.post(create, as_add_events(full))
    assert response.status_code == 400
    assert b"This needs your confirmation" in response.content
    assert b"Presentation" in response.content
    assert TeamEvent.objects.count() == 1
    response = host_client.post(create, as_add_events({**full, "confirm_overlaps": "1"}))
    assert response.status_code == 302
    created = TeamEvent.objects.get(name="Interview")
    assert created.is_draft and created.public and created.place_label == "Room B"
    assert list(created.leagues.all()) == [league] and list(created.teams.all()) == [team]
    assert list(created.staff_referees.all()) == [referee] and created.staff == "Jury 2"

    # A table event holds its table; a new event takes its category's public default
    # (Interview is public); any event can carry the scheduling choice.
    table = FieldFactory(tournament=tournament)
    at_noon = {"starts_at": local(tournament, 12), "ends_at": local(tournament, 12, 15)}
    host_client.post(
        create,
        as_add_events(
            payload(tournament, name="Table", teams=[team.pk], tables=[table.pk], **at_noon)
        ),
    )
    held = TeamEvent.objects.get(name="Table")
    assert list(held.fields.all()) == [table] and held.place_label == table.name
    assert held.public
    host_client.post(
        create,
        as_add_events(
            payload(
                tournament,
                name="Lunch",
                kind="lunch",
                scheduling="avoid",
                grid_after="restart",
                starts_at=local(tournament, 13),
                ends_at=local(tournament, 13, 15),
            )
        ),
    )
    lunch = TeamEvent.objects.get(name="Lunch")
    assert lunch.scheduling == "avoid" and lunch.grid_after == "restart"
    host_client.post(
        create,
        as_add_events(
            payload(
                tournament,
                name="Photo",
                kind="blocked",
                grid_after="restart",
                starts_at=local(tournament, 14),
                ends_at=local(tournament, 14, 15),
            )
        ),
    )
    assert TeamEvent.objects.get(name="Photo").scheduling == "avoid", "avoid category ticks itself"

    edit = url("team_event_edit", tournament, pk=created.pk)
    assert host_client.get(edit).status_code == 200
    response = host_client.post(
        edit,
        as_edit_event(
            payload(
                tournament,
                name="Jury talk",
                leagues=[league.pk],
                public_present="1",
                confirm_overlaps="1",
            )
        ),
    )
    assert response.status_code == 302
    created.refresh_from_db()
    assert created.name == "Jury talk" and not created.teams.exists()
    assert created.is_draft and not created.public, "an unticked public box saves as not public"

    cancel = url("team_event_cancel", tournament, pk=created.pk)
    assert host_client.get(cancel).status_code == 200
    host_client.post(cancel)
    created.refresh_from_db()
    assert created.status == "cancelled"
    # Saving the edit form no longer changes the status; Reinstate is its own command.
    host_client.post(
        edit, as_edit_event(payload(tournament, leagues=[league.pk], confirm_overlaps="1"))
    )
    created.refresh_from_db()
    assert created.status == "cancelled"
    reinstate = host_client.post(url("team_event_reinstate", tournament, pk=created.pk))
    assert reinstate.status_code == 302
    created.refresh_from_db()
    assert created.status == "scheduled"

    assert host_client.post(url("team_event_delete", tournament, pk=created.pk)).status_code == 302
    assert not TeamEvent.objects.filter(pk=created.pk).exists()
    actions = set(
        LogEntry.objects.filter(
            content_type__model="teamevent", object_pk=str(created.pk)
        ).values_list("action", flat=True)
    )
    assert actions == {LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE}


# --- list, series and publish ----------------------------------------------------------


def test_the_calendar_list_publish_and_who_is_kept_out(
    host_client, client_for, tournament, league, team
):
    """The old events page redirects, the list shows conflicts, the old publish page hands the
    drafts to the calendar's pop-up (scoped to a series on request), outsiders are refused."""
    old = url("team_event_list", tournament)
    response = host_client.get(old + f"?league={league.pk}&team=x&day=nonsense")
    assert response.status_code == 302
    assert response["Location"].startswith(url("calendar", tournament) + "?view=list")
    assert f"league={league.pk}" in response["Location"]

    second = TeamFactory(league=league)
    ready1 = event(tournament, teams=[team], name="Ready 1", series="s1")
    ready2 = event(tournament, teams=[second], name="Ready 2", room="Room C")
    nobody = event(
        tournament,
        name="Nobody",
        room="",
        starts_at=stamp(tournament, 18),
        ends_at=stamp(tournament, 18, 15),
    )
    page = url("team_event_publish", tournament)
    listing = host_client.get(url("calendar", tournament) + "?view=list").content.decode()
    assert '<span class="pill warn">' not in listing
    event(tournament, teams=[team], name="Clash")
    listing = host_client.get(url("calendar", tournament) + "?view=list").content.decode()
    assert '<span class="pill warn">2 conflicts</span>' in listing
    clash = TeamEvent.objects.get(name="Clash")

    keys = publish_keys(host_client.get(page))
    assert keys == [f"event:{e.pk}" for e in (ready1, ready2, clash, nobody)]
    assert publish_keys(host_client.get(page, {"series": "s1"})) == [f"event:{ready1.pk}"]
    assert not TeamEvent.objects.filter(published_at__isnull=False).exists()
    # The pop-up's preview lists them; publishing the selected ones publishes only those.
    preview = host_client.get(
        url("calendar_publish_preview", tournament), {"items": ",".join(keys)}
    ).json()
    assert {i["code"] for i in preview["items"]} == {"Ready 1", "Ready 2", "Nobody", "Clash"}
    assert all(i["kind"] == "event" and i["what"] == "is new" for i in preview["items"])
    done = publish_items(host_client, tournament, [("event", ready1.pk), ("event", ready2.pk)])
    assert done.status_code == 200 and "2 calendar item(s)" in done.json()["message"]
    assert {e.name: e.publish_state for e in TeamEvent.objects.all()} == {
        "Ready 1": "published",
        "Ready 2": "published",
        "Nobody": "draft",
        "Clash": "draft",
    }
    assert host_client.post(page).status_code == 302  # an old form post publishes nothing itself

    # Kept out: the anonymous visitor (private tournament) and a scorer; another tournament's event.
    response = client_for("anon").get(old)
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/?next=")
    scorer = client_for("referee")
    create = url("team_event_create", tournament)
    assert scorer.post(create, as_add_events(payload(tournament))).status_code == 403
    assert scorer.post(url("team_event_delete", tournament, pk=nobody.pk)).status_code == 403
    from core.tests.factories import TournamentFactory

    row = event(TournamentFactory())
    assert host_client.get(url("team_event_edit", tournament, pk=row.pk)).status_code == 404
    from core.forms.team_event import staff_users_for
    from core.models import Person
    from core.tests.factories import UserFactory

    user = UserFactory()
    Person.objects.create(tournament=tournament, user=user, first_name="V", last_name="Olunteer")
    assert user in staff_users_for(tournament), "a volunteer's account can run an event"


# --- who may edit what -----------------------------------------------------------------


def test_committee_scope_over_events_and_leagues(
    client_for, tournament, soccer_league, rescue_league
):
    """One world: the soccer committee on events of its own league, another's, both, and the
    whole competition (create, edit, cancel, delete, publish), against the host."""
    committee = client_for("soccer.committee")
    host = client_for("host")
    # A publish only touches the committee's own drafts.
    draft = event(tournament, leagues=[soccer_league], name="Draft")
    foreign_draft = event(tournament, leagues=[rescue_league], name="Foreign draft")
    assert publish_keys(committee.get(url("team_event_publish", tournament))) == [
        f"event:{draft.pk}"
    ]
    response = publish_items(
        committee, tournament, [("event", draft.pk), ("event", foreign_draft.pk)]
    )
    assert response.status_code == 200
    draft.refresh_from_db()
    foreign_draft.refresh_from_db()
    assert (draft.publish_state, foreign_draft.publish_state) == ("published", "draft")

    # Creating: the whole competition and another league's audience are not theirs.
    rescue_team = TeamFactory(league=rescue_league)
    create = url("team_event_create", tournament)
    before = TeamEvent.objects.count()
    at_four = {"starts_at": local(tournament, 16), "ends_at": local(tournament, 16, 15)}
    for audience in ({}, {"leagues": [rescue_league.pk]}, {"teams": [rescue_team.pk]}):
        response = committee.post(create, as_add_events(payload(tournament, **audience, **at_four)))
        assert response.status_code == 400, audience
    assert TeamEvent.objects.count() == before
    own = payload(tournament, leagues=[soccer_league.pk], **at_four)
    assert committee.post(create, as_add_events(own)).status_code == 302

    mine = event(tournament, leagues=[soccer_league], name="Mine")
    theirs = event(tournament, leagues=[rescue_league], name="Rescue's")
    both = event(tournament, leagues=[soccer_league, rescue_league], name="Both")
    everyone = event(tournament, name="Everyone")
    assert committee.get(url("team_event_edit", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_delete", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_cancel", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_delete", tournament, pk=mine.pk)).status_code == 302

    # V3-4: another league's event asks first, on cancel and delete as on edit.
    cancel = url("team_event_cancel", tournament, pk=theirs.pk)
    assert committee.post(cancel).status_code == 400
    theirs.refresh_from_db()
    assert not theirs.is_cancelled
    assert committee.post(cancel, {"confirm_leagues": "1"}).status_code == 302
    delete = url("team_event_delete", tournament, pk=both.pk)
    asked = committee.post(delete)  # C-CAL-1: any league, with a confirmation
    assert asked.status_code == 400 and b"Nothing has been changed" in asked.content
    assert (
        b"whose schedule you may not edit" in asked.content and b"confirm_leagues" in asked.content
    )
    assert TeamEvent.objects.filter(pk=both.pk).exists()
    assert committee.post(delete, {"confirm_leagues": "1"}).status_code == 302
    assert not TeamEvent.objects.filter(pk=both.pk).exists()
    # A host has no foreign league, so it is not asked.
    foreign = event(tournament, leagues=[rescue_league], name="Foreign")
    foreign_cancel = url("team_event_cancel", tournament, pk=foreign.pk)
    assert host.post(foreign_cancel).status_code == 302

    # A mixed-sport event: any committee involved edits it and keeps the other sport's part.
    mixed = event(tournament, leagues=[soccer_league], teams=[rescue_team])
    edit = url("team_event_edit", tournament, pk=mixed.pk)
    data = payload(tournament, leagues=[soccer_league.pk], teams=[rescue_team.pk], name="Renamed")
    # It touches a league the soccer committee cannot schedule: they confirm first (C-CAL-1).
    asked = committee.post(edit, as_edit_event(data))
    assert asked.status_code == 400 and b"leagues you do not schedule" in asked.content
    mixed.refresh_from_db()
    assert mixed.name != "Renamed"
    confirmed = {**data, "confirm_leagues": "1", "confirm_overlaps": "1"}
    assert committee.post(edit, as_edit_event(confirmed)).status_code == 302
    mixed.refresh_from_db()
    assert mixed.name == "Renamed" and list(mixed.teams.all()) == [rescue_team]


# --- cancel, reinstate and delete as commands (W3-A17) -------------------------------------

make_event = event


def _item(tournament, league, **fields):
    return make_event(tournament, leagues=[league], **fields)


def _command(client, name, tournament, event, body=None):
    return client.post(
        url(name, tournament, pk=event.pk),
        data=json.dumps({"token": event.updated_at.isoformat(), **(body or {})}),
        content_type="application/json",
        headers={"X-Requested-With": "fetch", "Accept": "application/json"},
    )


def _audit(event):
    return LogEntry.objects.filter(content_type__model="teamevent", object_pk=str(event.pk))


def test_item_commands_answer_with_state_refuse_stale_tokens_and_ask_confirmation(
    host_client, client_for, tournament, league, rescue_league
):
    event = _item(tournament, league)
    before = _audit(event).count()
    r = _command(host_client, "team_event_cancel", tournament, event)
    assert r.status_code == 200 and r.json()["ok"] is True
    event.refresh_from_db()
    assert r.json()["state"]["item"] == {
        "id": event.pk,
        "status": "cancelled",
        "cancelled": True,
        "publish_state": event.publish_state,
        "token": event.updated_at.isoformat(),
    }
    assert event.status == "cancelled" and _audit(event).count() == before + 1
    # A cancelled item stays in the calendar data, faded and not draggable.
    data = host_client.get(url("calendar_data", tournament)).json()
    (item,) = [e for e in data["events"] if e["id"] == event.pk]
    assert item["cancelled"] is True and item["edit"] is False and item["held"] == []
    assert item["url"]  # double-click still opens the edit page
    r = _command(host_client, "team_event_reinstate", tournament, event)
    assert r.status_code == 200 and r.json()["state"]["item"]["cancelled"] is False
    event.refresh_from_db()
    assert event.status == "scheduled" and _audit(event).count() == before + 2

    # Stale or missing tokens are refused without writing.
    for command, missing in (
        ("team_event_cancel", False),
        ("team_event_reinstate", False),
        ("team_event_delete", False),
        ("team_event_cancel", True),
    ):
        other = TeamEvent.objects.get(pk=event.pk)
        other.name = f"Another editor's change ({command}, {missing})"
        other.save()
        count = _audit(event).count()
        response = _command(
            host_client, command, tournament, event, {"token": None} if missing else None
        )
        assert response.status_code == 409 and response.json()["stale"], (command, missing)
        assert response.json()["state"]["item"]["token"] == other.updated_at.isoformat()
        event.refresh_from_db()
        assert event.name == other.name and event.status == "scheduled"
        assert _audit(event).count() == count
    # The same stale rule on the edit form keeps the original token and the draft.
    edit = url("team_event_edit", tournament, pk=event.pk)
    token = host_client.get(edit).context["form"]["token"].value()
    event.staff = "New instructions"
    event.save()
    draft = as_edit_event(payload(tournament, name="Panel", leagues=[league.pk]))
    refused = host_client.post(edit, {**draft, "token": token})
    assert refused.status_code == 409
    assert refused.context["form"]["token"].value() == token
    assert refused.context["form"]["name"].value() == "Panel"
    event.refresh_from_db()
    assert event.staff == "New instructions" and event.name != "Panel"

    # A league you may not edit needs the confirmation in the command.
    committee = client_for("soccer.committee")
    foreign = make_event(tournament, leagues=[rescue_league])
    r = _command(committee, "team_event_cancel", tournament, foreign)
    assert r.status_code == 409 and r.json()["needs_confirm"] is True
    assert r.json()["confirm"] == {"leagues": True}
    foreign.refresh_from_db()
    assert foreign.status == "scheduled"
    r = _command(committee, "team_event_cancel", tournament, foreign, {"confirm_leagues": True})
    assert r.status_code == 200
    foreign.refresh_from_db()
    assert foreign.status == "cancelled"
    # RA note 11: rcj.command posts back {confirm: <the answer's confirm>} as it was asked.
    again = make_event(tournament, leagues=[rescue_league], name="Again")
    asked = _command(committee, "team_event_cancel", tournament, again)
    assert asked.status_code == 409
    r = _command(
        committee, "team_event_cancel", tournament, again, {"confirm": asked.json()["confirm"]}
    )
    assert r.status_code == 200, r.json()
    again.refresh_from_db()
    assert again.status == "cancelled"

    # Delete removes the item and names where to go next.
    r = _command(host_client, "team_event_delete", tournament, event)
    assert r.status_code == 200
    body = r.json()
    assert body["state"]["removed"] is True and body["state"]["next"].endswith("/calendar/")
    assert body["message"].startswith("Deleted ") and "Activity log" in body["message"]
    assert not TeamEvent.objects.filter(pk=event.pk).exists()
    assert _audit(event).filter(action=LogEntry.Action.DELETE).count() == 1
