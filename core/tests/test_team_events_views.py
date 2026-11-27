"""Team events: the host list, the editor, the series generator, publish, who may edit what (#435)."""

import datetime
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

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
            "new_room": "Room B",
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
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events(payload(tournament, leagues=[league.pk], teams=[team.pk])),
    )
    assert response.status_code == 302
    created = TeamEvent.objects.get()
    assert created.is_draft and created.place_label == "Room B"
    assert list(created.leagues.all()) == [league] and list(created.teams.all()) == [team]

    edit = url("team_event_edit", tournament, pk=created.pk)
    assert host_client.get(edit).status_code == 200
    response = host_client.post(
        edit, as_edit_event(payload(tournament, name="Jury talk", leagues=[league.pk]))
    )
    assert response.status_code == 302
    created.refresh_from_db()
    assert created.name == "Jury talk" and not created.teams.exists()

    assert host_client.get(url("team_event_cancel", tournament, pk=created.pk)).status_code == 200
    host_client.post(url("team_event_cancel", tournament, pk=created.pk))
    created.refresh_from_db()
    assert created.status == "cancelled"
    # Saving the edit form no longer changes the status; Reinstate is its own command.
    host_client.post(edit, as_edit_event(payload(tournament, leagues=[league.pk])))
    created.refresh_from_db()
    assert created.status == "cancelled"
    assert (
        host_client.post(url("team_event_reinstate", tournament, pk=created.pk)).status_code == 302
    )
    created.refresh_from_db()
    assert created.status == "scheduled"

    assert host_client.post(url("team_event_delete", tournament, pk=created.pk)).status_code == 302
    assert not TeamEvent.objects.exists()
    actions = set(
        LogEntry.objects.filter(
            content_type__model="teamevent", object_pk=str(created.pk)
        ).values_list("action", flat=True)
    )
    assert actions == {LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE}


def test_form_errors_return_400_and_save_nothing(host_client, tournament, team):
    bad = payload(tournament, ends_at=local(tournament, 9), teams=[team.pk])
    response = host_client.post(url("team_event_create", tournament), as_add_events(bad))
    assert response.status_code == 400 and b"must end after it starts" in response.content
    assert not TeamEvent.objects.exists()


def test_overlap_asks_for_confirmation_then_saves(host_client, tournament, team):
    event(tournament, teams=[team], name="Presentation")
    create = url("team_event_create", tournament)
    response = host_client.post(create, as_add_events(payload(tournament, teams=[team.pk])))
    assert response.status_code == 400
    assert (
        b"This needs your confirmation" in response.content and b"Presentation" in response.content
    )
    assert TeamEvent.objects.count() == 1
    response = host_client.post(
        create, as_add_events(payload(tournament, teams=[team.pk], confirm_overlaps="1"))
    )
    assert response.status_code == 302 and TeamEvent.objects.count() == 2


def test_the_form_saves_drafts_and_the_public_tick(host_client, tournament, team):
    create = url("team_event_create", tournament)
    ok = host_client.post(
        create, as_add_events(payload(tournament, teams=[team.pk], public="on", public_present="1"))
    )
    saved = TeamEvent.objects.get()
    assert ok.status_code == 302 and saved.is_draft and saved.public
    edit = url("team_event_edit", tournament, pk=saved.pk)
    host_client.post(edit, as_edit_event(payload(tournament, teams=[team.pk], public_present="1")))
    saved.refresh_from_db()
    assert saved.is_draft and not saved.public


def test_a_new_event_takes_the_public_default_of_its_category(host_client, tournament, team):
    host_client.post(
        url("team_event_create", tournament), as_add_events(payload(tournament, teams=[team.pk]))
    )
    assert TeamEvent.objects.get().public  # Interview is public by default


def test_linked_staff_are_saved(host_client, tournament, team):
    referee = RefereeFactory(tournament=tournament)
    host_client.post(
        url("team_event_create", tournament),
        as_add_events(
            payload(tournament, teams=[team.pk], staff_referees=[referee.pk], staff="Jury 2")
        ),
    )
    saved = TeamEvent.objects.get()
    assert list(saved.staff_referees.all()) == [referee] and saved.staff == "Jury 2"


def test_staff_referee_of_another_tournament_is_not_a_choice(host_client, tournament, team):
    foreign = RefereeFactory()
    response = host_client.post(
        url("team_event_create", tournament),
        as_add_events(payload(tournament, teams=[team.pk], staff_referees=[foreign.pk])),
    )
    assert response.status_code == 400 and not TeamEvent.objects.exists()


def test_a_table_event_holds_its_table(host_client, tournament, team):
    table = FieldFactory(tournament=tournament)
    host_client.post(
        url("team_event_create", tournament),
        as_add_events(payload(tournament, teams=[team.pk], tables=[table.pk], new_room="")),
    )
    saved = TeamEvent.objects.get()
    assert list(saved.fields.all()) == [table] and saved.place_label == table.name


# --- list ------------------------------------------------------------------------------


def test_the_old_events_page_redirects_to_the_calendar_list(host_client, tournament, league, team):
    other_league = LeagueFactory(tournament=tournament, abbrev="OTH")
    other_team = TeamFactory(league=other_league)
    event(tournament, teams=[team], name="One")
    event(
        tournament,
        teams=[other_team],
        name="Two",
        starts_at=stamp(tournament, 11),
        ends_at=stamp(tournament, 11, 15),
    )
    event(
        tournament,
        leagues=[other_league],
        name="Prizegiving",
        kind="award",
        published_at=timezone.now(),
    )
    old = url("team_event_list", tournament)
    response = host_client.get(old + f"?league={league.pk}&team=x&day=nonsense")
    assert response.status_code == 302
    assert response["Location"].startswith(url("calendar", tournament) + "?view=list")
    assert f"league={league.pk}" in response["Location"]
    html = host_client.get(response["Location"]).content.decode()
    # The league filter greys nothing out here: it hides the other leagues' events.
    rows = {
        n: f'data-item="event:{e.pk}"' for n, e in ((e.name, e) for e in TeamEvent.objects.all())
    }
    assert rows["One"] in html
    one = html.split(rows["One"])[1].split(">")[0]
    two = html.split(rows["Two"])[1].split(">")[0]
    prize = html.split(rows["Prizegiving"])[1].split(">")[0]
    assert "hidden" not in one and "hidden" in two and "hidden" in prize


def test_the_calendar_list_shows_the_conflicts(host_client, tournament, team):
    event(tournament, teams=[team], name="A")
    event(tournament, teams=[team], name="B")
    html = host_client.get(url("calendar", tournament) + "?view=list").content.decode()
    assert "cal2-pill warn" in html and "conflict" in html


def test_the_calendar_query_count_is_flat(
    host_client, tournament, league, django_assert_max_num_queries
):
    teams = [TeamFactory(league=league) for _ in range(3)]
    for index in range(3):
        event(tournament, teams=teams, name=f"E{index}")
    page = url("calendar", tournament) + "?view=list"
    host_client.get(page)  # warm caches
    # 60 before the room column of the items; +3 for the people on every item (the seat rows of
    # the items and the referees each match needs); +2 for the matches and runs on the items'
    # locations or with their people (core.calendar.busy), all constant in the number of items. The
    # user's preferences (sidebar filter dots, the grid's size) are read once a request.
    with django_assert_max_num_queries(66):  # + the running-tournaments banner
        host_client.get(page)
    for index in range(20):
        event(tournament, teams=teams, name=f"F{index}")
    with django_assert_max_num_queries(66):
        host_client.get(page)


# --- series and publish ----------------------------------------------------------------


def test_the_old_publish_page_hands_the_drafts_to_the_calendars_popup(
    host_client, tournament, league, team
):
    second = TeamFactory(league=league)
    ready1 = event(tournament, teams=[team], name="Ready 1")
    ready2 = event(tournament, teams=[second], name="Ready 2")
    nobody = event(tournament, name="Nobody", room="")
    page = url("team_event_publish", tournament)
    keys = publish_keys(host_client.get(page))
    assert keys == [f"event:{e.pk}" for e in (ready1, ready2, nobody)]
    # The pop-up's preview lists them; the one with no place cannot be published (the batch is
    # refused with the words), the ready ones can.
    preview = host_client.get(
        url("calendar_publish_preview", tournament), {"items": ",".join(keys)}
    ).json()
    assert {i["code"] for i in preview["items"]} == {"Ready 1", "Ready 2", "Nobody"}
    assert all(i["kind"] == "event" and i["what"] == "is new" for i in preview["items"])
    refused = publish_items(host_client, tournament, [("event", ready1.pk), ("event", nobody.pk)])
    assert refused.status_code == 400 and "no location or field" in refused.content.decode()
    assert not TeamEvent.objects.filter(published_at__isnull=False).exists()
    done = publish_items(host_client, tournament, [("event", ready1.pk), ("event", ready2.pk)])
    assert done.status_code == 200 and "2 calendar item(s)" in done.json()["message"]
    assert {e.name: e.publish_state for e in TeamEvent.objects.all()} == {
        "Ready 1": "published",
        "Ready 2": "published",
        "Nobody": "draft",
    }
    assert host_client.post(page).status_code == 302  # an old form post publishes nothing itself


def test_publish_scopes_to_a_series(host_client, tournament, team):
    inside = event(tournament, teams=[team], name="In series", series="s1")
    event(tournament, teams=[team], name="Alone")
    keys = publish_keys(host_client.get(url("team_event_publish", tournament), {"series": "s1"}))
    assert keys == [f"event:{inside.pk}"]
    assert not TeamEvent.objects.filter(published_at__isnull=False).exists()


# --- who may edit what -----------------------------------------------------------------


def test_committee_edits_any_event_but_the_whole_competition_one(
    client_for, tournament, soccer_league, rescue_league
):
    mine = event(tournament, leagues=[soccer_league], name="Mine")
    theirs = event(tournament, leagues=[rescue_league], name="Rescue's")
    both = event(tournament, leagues=[soccer_league, rescue_league], name="Both")
    everyone = event(tournament, name="Everyone")
    committee = client_for("soccer.committee")

    assert committee.get(url("calendar", tournament) + "?view=list").status_code == 200
    for allowed in (mine, both, theirs):  # C-CAL-1: any league, with a confirmation on save
        assert committee.get(url("team_event_edit", tournament, pk=allowed.pk)).status_code == 200
    assert committee.get(url("team_event_edit", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_delete", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_cancel", tournament, pk=everyone.pk)).status_code == 403
    assert committee.post(url("team_event_delete", tournament, pk=mine.pk)).status_code == 302
    # V3-4: another league's event asks first, on cancel and delete as on edit.
    cancel = url("team_event_cancel", tournament, pk=theirs.pk)
    assert committee.get(cancel).status_code == 200
    assert committee.post(cancel).status_code == 400
    theirs.refresh_from_db()
    assert not theirs.is_cancelled
    assert committee.post(cancel, {"confirm_leagues": "1"}).status_code == 302
    assert set(TeamEvent.objects.values_list("name", flat=True)) == {
        "Rescue's",
        "Both",
        "Everyone",
    }


def test_committee_create_asks_before_touching_other_leagues_and_leaves_the_competition_to_hosts(
    client_for, tournament, soccer_league, rescue_league
):
    rescue_team = TeamFactory(league=rescue_league)
    committee = client_for("soccer.committee")
    create = url("team_event_create", tournament)
    assert (
        committee.post(create, as_add_events(payload(tournament))).status_code == 400
    )  # whole competition
    assert (
        committee.post(
            create, as_add_events(payload(tournament, leagues=[rescue_league.pk]))
        ).status_code
        == 400
    )
    assert (
        committee.post(
            create, as_add_events(payload(tournament, teams=[rescue_team.pk]))
        ).status_code
        == 400
    )
    assert not TeamEvent.objects.exists()
    assert (
        committee.post(
            create, as_add_events(payload(tournament, leagues=[soccer_league.pk]))
        ).status_code
        == 302
    )


def test_any_committee_involved_edits_a_mixed_sport_event_and_keeps_the_other_sports_part(
    client_for, tournament, soccer_league, rescue_league
):
    rescue_team = TeamFactory(league=rescue_league)
    mixed = event(tournament, leagues=[soccer_league], teams=[rescue_team])
    edit = url("team_event_edit", tournament, pk=mixed.pk)
    soccer = client_for("soccer.committee")
    page = soccer.get(edit)
    assert page.status_code == 200
    # The rescue team stays offered, so saving does not drop it.
    assert rescue_team.pk in page.context["form"].fields["audience"].directory.teams
    data = payload(tournament, leagues=[soccer_league.pk], teams=[rescue_team.pk], name="Renamed")
    # It touches a league the soccer committee cannot schedule: they confirm first (C-CAL-1).
    asked = soccer.post(edit, as_edit_event(data))
    assert asked.status_code == 400 and b"leagues you do not schedule" in asked.content
    mixed.refresh_from_db()
    assert mixed.name != "Renamed"
    assert soccer.post(edit, as_edit_event({**data, "confirm_leagues": "1"})).status_code == 302
    mixed.refresh_from_db()
    assert mixed.name == "Renamed" and list(mixed.teams.all()) == [rescue_team]
    assert client_for("rescue.committee").get(edit).status_code == 200
    assert client_for("host").get(edit).status_code == 200


def test_a_committee_edits_another_leagues_event_after_a_confirmation_but_not_a_competition_one(
    client_for, tournament, soccer_league, rescue_league
):
    only_rescue = event(tournament, leagues=[rescue_league])
    edit = url("team_event_edit", tournament, pk=only_rescue.pk)
    committee = client_for("soccer.committee")
    assert committee.get(edit).status_code == 200
    data = payload(tournament, leagues=[rescue_league.pk], name="Moved")
    assert committee.post(edit, as_edit_event(data)).status_code == 400
    assert committee.post(edit, as_edit_event({**data, "confirm_leagues": "1"})).status_code == 302
    only_rescue.refresh_from_db()
    assert only_rescue.name == "Moved"
    everyone = event(tournament, name="Everyone")
    assert committee.get(url("team_event_edit", tournament, pk=everyone.pk)).status_code == 403
    assert (
        client_for("host").get(url("team_event_edit", tournament, pk=everyone.pk)).status_code
        == 200
    )


def test_a_committee_publish_only_touches_its_own_drafts(
    client_for, tournament, soccer_league, rescue_league
):
    mine = event(tournament, leagues=[soccer_league], name="Mine")
    theirs = event(tournament, leagues=[rescue_league], name="Theirs")
    committee = client_for("soccer.committee")
    assert publish_keys(committee.get(url("team_event_publish", tournament))) == [
        f"event:{mine.pk}"
    ]
    response = publish_items(committee, tournament, [("event", mine.pk), ("event", theirs.pk)])
    assert response.status_code == 200
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert (mine.publish_state, theirs.publish_state) == ("published", "draft")


def test_anonymous_and_scorer_are_kept_out(client_for, tournament, team):
    row = event(tournament, teams=[team])
    response = client_for("anon").get(url("team_event_list", tournament))  # private
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/?next=")
    scorer = client_for("referee")
    assert (
        scorer.post(
            url("team_event_create", tournament), as_add_events(payload(tournament))
        ).status_code
        == 403
    )
    assert scorer.post(url("team_event_delete", tournament, pk=row.pk)).status_code == 403


def test_an_event_of_another_tournament_is_a_404(host_client, tournament, team):
    from core.tests.factories import TournamentFactory

    foreign = TournamentFactory()
    row = event(foreign)
    assert host_client.get(url("team_event_edit", tournament, pk=row.pk)).status_code == 404


def test_archived_tournament_answers_423(host_client, tournament, team):
    row = event(tournament, teams=[team])
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])
    for name in ("team_event_create", "team_event_publish"):
        assert (
            host_client.post(url(name, tournament), as_add_events(payload(tournament))).status_code
            == 423
        )
    for name in ("team_event_edit", "team_event_cancel", "team_event_delete"):
        assert (
            host_client.post(url(name, tournament, pk=row.pk), payload(tournament)).status_code
            == 423
        )
    row.refresh_from_db()
    assert row.status == "scheduled" and TeamEvent.objects.count() == 1


def test_writes_leave_no_unlogged_row(host_client, tournament, league, team):
    # ``tests.audit_guard`` fails the test itself if a write to an audited model is unlogged.
    host_client.post(
        url("team_event_create", tournament), as_add_events(payload(tournament, teams=[team.pk]))
    )
    row = TeamEvent.objects.get()
    host_client.post(url("team_event_publish", tournament))
    host_client.post(url("team_event_cancel", tournament, pk=row.pk))


def test_a_volunteers_account_can_be_chosen_to_run_an_event(tournament):
    from core.forms.team_event import staff_users_for
    from core.models import Person
    from core.tests.factories import UserFactory

    user = UserFactory()
    Person.objects.create(tournament=tournament, user=user, first_name="V", last_name="Olunteer")
    assert user in staff_users_for(tournament)


def test_v3_4_a_committee_deleting_or_cancelling_another_leagues_event_confirms_first(
    client_for, tournament, soccer_league, rescue_league
):
    both = event(tournament, leagues=[soccer_league, rescue_league], name="Both")
    committee = client_for("soccer.committee")
    delete = url("team_event_delete", tournament, pk=both.pk)
    page = committee.get(delete)
    assert b"whose schedule you may not edit" in page.content and b"confirm_leagues" in page.content
    asked = committee.post(delete)
    assert asked.status_code == 400 and b"Nothing has been changed" in asked.content
    assert TeamEvent.objects.filter(pk=both.pk).exists()
    assert committee.post(delete, {"confirm_leagues": "1"}).status_code == 302
    assert not TeamEvent.objects.filter(pk=both.pk).exists()
    # A host has no foreign league, so it is not asked.
    mine = event(tournament, leagues=[rescue_league], name="Rescue's")
    host = client_for("host")
    assert (
        b"confirm_leagues" not in host.get(url("team_event_cancel", tournament, pk=mine.pk)).content
    )
    assert host.post(url("team_event_cancel", tournament, pk=mine.pk)).status_code == 302


def test_v3_21_the_delete_page_says_notified_people_get_a_no_longer_on_your_schedule_notice(
    host_client, tournament, soccer_league
):
    mine = event(tournament, leagues=[soccer_league], name="Mine")
    page = host_client.get(url("team_event_delete", tournament, pk=mine.pk))
    assert b"No longer on your" in page.content
    assert b"are not told it is gone" not in page.content


def test_the_form_has_the_scheduling_choice_and_any_event_can_carry_it(
    host_client, tournament, league
):
    html = host_client.get(url("team_event_create", tournament)).content.decode()
    assert "Avoid: nothing is scheduled here" in html
    assert "Try to avoid: matches are scheduled here only with a warning" in html
    host_client.post(
        url("team_event_create", tournament),
        as_add_events(
            payload(
                tournament, name="Lunch", kind="lunch", scheduling="avoid", grid_after="restart"
            )
        ),
    )
    lunch = TeamEvent.objects.get(name="Lunch")
    assert lunch.scheduling == "avoid" and lunch.grid_after == "restart"


def test_a_new_avoid_category_ticks_its_label_for_you(host_client, tournament, league):
    host_client.post(
        url("team_event_create", tournament),
        as_add_events(payload(tournament, name="Photo", kind="blocked", grid_after="restart")),
    )
    assert TeamEvent.objects.get(name="Photo").scheduling == "avoid"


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


def test_cancel_and_reinstate_commands_answer_with_state_and_log_one_entry_each(
    host_client, tournament, league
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
    r = _command(host_client, "team_event_reinstate", tournament, event)
    assert r.status_code == 200 and r.json()["state"]["item"]["cancelled"] is False
    event.refresh_from_db()
    assert event.status == "scheduled" and _audit(event).count() == before + 2


@pytest.mark.parametrize(
    "command", ["team_event_cancel", "team_event_reinstate", "team_event_delete"]
)
@pytest.mark.parametrize("missing", [False, True])
def test_item_commands_refuse_stale_or_missing_tokens_without_writing(
    host_client, tournament, league, command, missing
):
    event = _item(tournament, league)
    other = TeamEvent.objects.get(pk=event.pk)
    other.name = "Another editor's change"
    other.save()
    before = _audit(event).count()
    response = _command(
        host_client, command, tournament, event, {"token": None} if missing else None
    )
    assert response.status_code == 409 and response.json()["stale"]
    assert response.json()["state"]["item"]["token"] == other.updated_at.isoformat()
    event.refresh_from_db()
    assert event.name == other.name and event.status == "scheduled"
    assert _audit(event).count() == before


def test_delete_command_removes_the_item_and_names_where_to_go_next(
    host_client, tournament, league
):
    event = _item(tournament, league)
    r = _command(host_client, "team_event_delete", tournament, event)
    assert r.status_code == 200
    body = r.json()
    assert body["state"]["removed"] is True and body["state"]["next"].endswith("/calendar/")
    assert body["message"].startswith("Deleted ") and "Activity log" in body["message"]
    assert not TeamEvent.objects.filter(pk=event.pk).exists()
    assert _audit(event).filter(action=LogEntry.Action.DELETE).count() == 1


def test_a_league_you_may_not_edit_needs_the_confirmation_in_the_command(
    client, tournament, league, soccer_league, rescue_league
):
    from tests.helpers import make_caller

    committee = make_caller("soccer.committee", tournament)
    client.force_login(committee)
    event = make_event(tournament, leagues=[rescue_league])
    r = _command(client, "team_event_cancel", tournament, event)
    assert r.status_code == 409 and r.json()["needs_confirm"] is True
    assert r.json()["confirm"] == {"leagues": True}
    event.refresh_from_db()
    assert event.status == "scheduled"
    r = _command(client, "team_event_cancel", tournament, event, {"confirm_leagues": True})
    assert r.status_code == 200
    event.refresh_from_db()
    assert event.status == "cancelled"


def test_the_command_accepts_the_confirm_shape_it_asked_for(
    client, tournament, league, soccer_league, rescue_league
):
    """RA note 11: rcj.command posts back {confirm: <the answer's confirm>}."""
    from tests.helpers import make_caller

    client.force_login(make_caller("soccer.committee", tournament))
    event = make_event(tournament, leagues=[rescue_league])
    asked = _command(client, "team_event_cancel", tournament, event)
    assert asked.status_code == 409
    r = _command(
        client, "team_event_cancel", tournament, event, {"confirm": asked.json()["confirm"]}
    )
    assert r.status_code == 200, r.json()
    event.refresh_from_db()
    assert event.status == "cancelled"


def test_the_plain_post_still_redirects_and_the_edit_form_has_no_status_choice(
    host_client, tournament, league
):
    event = _item(tournament, league)
    page = host_client.get(url("team_event_edit", tournament, pk=event.pk)).content.decode()
    assert 'name="status"' not in page
    assert "Cancel the calendar item" in page and "Delete the calendar item" in page
    assert host_client.post(url("team_event_cancel", tournament, pk=event.pk)).status_code == 302


def test_a_cancelled_item_stays_in_the_calendar_data_faded_and_not_draggable(
    host_client, tournament, league
):
    event = _item(tournament, league, status="cancelled")
    data = host_client.get(url("calendar_data", tournament)).json()
    (item,) = [e for e in data["events"] if e["id"] == event.pk]
    assert item["cancelled"] is True and item["edit"] is False and item["held"] == []
    assert item["url"]  # double-click still opens the edit page
    page = host_client.get(url("calendar", tournament) + "?view=list").content.decode()
    assert "is-cancelled" in page and "Cancelled" in page
