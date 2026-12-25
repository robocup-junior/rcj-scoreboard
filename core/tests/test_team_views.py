"""Team roster (per-league and tournament-wide) and CRUD views."""

import html
import re
from urllib.parse import quote

import pytest
from django.db import connection

from core.models import Team, TeamContact
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.tests.factories import MatchFactory
from tests.helpers import change, signed_in, team_edit_token, url

pytestmark = pytest.mark.django_db

BLANK = {
    "contacts-TOTAL_FORMS": "0",
    "contacts-INITIAL_FORMS": "0",
    "start_number": "",
    "seed": "",
    "mentor_name": "",
    "mentor_email": "",
    "members": "",
}


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Goner", mentor_name="Parent Name")


NO_SCHEDULE_BUTTON = "Public team schedule"


def _links_volunteer(tournament):
    from core.tests.factories import PersonFactory

    user = UserFactory()
    PersonFactory(tournament=tournament, user=user)
    return signed_in(user)


@pytest.mark.sweep
def test_rosters_gate_members_and_actions_per_caller(client_for, public_tournament, league, team):
    """One world, every caller on both rosters: member fields and host chrome per role, the
    name links to the schedule with no schedule button, no row delete button, ordering."""
    other = TeamFactory(league=league, name="Other")
    contact_user = UserFactory()
    TeamContact.objects.create(team=other, email=contact_user.email, kind="mentor")
    contact = signed_in(contact_user)
    # (caller, sees member fields or None when nobody asserts it): a referee is the low role
    # (not a public page).
    callers = {
        "referee": (client_for("referee"), False),
        "host": (client_for("host"), True),
        "linked volunteer": (_links_volunteer(public_tournament), None),
        "team contact": (contact, None),
    }
    bodies = {}
    for view in ("team_list", "team_list_all"):
        page_url = url(view, league)
        for role, (caller, sees_members) in callers.items():
            body = bodies[view, role] = caller.get(page_url).content.decode()
            label = f"{view} as {role}"
            assert "Goner" in body, label
            if sees_members is not None:
                assert ("Parent Name" in body) is sees_members, label
            assert NO_SCHEDULE_BUTTON not in body, label
            if role in ("referee", "linked volunteer", "team contact"):
                # nothing left for them to do in a row
                assert ">Actions</th>" not in body, label
            for row_team in (team, other):
                schedule = url("team_schedule", row_team)
                assert f'href="{schedule}">{row_team.name}</a>' in body, label
            assert url("team_delete", team) not in body, label
            if role == "host":
                assert url("team_edit", team) in body, label
    body = bodies["team_list", "host"]
    assert "New team" in body and "Import CSV" in body
    assert f"Teams — {league.name} " in body
    assert f'<span class="small text-muted">{league.abbrev}</span>' in body
    referee_body = bodies["team_list", "referee"]
    assert "New team" not in referee_body and "Import CSV" not in referee_body

    empty = LeagueFactory(tournament=public_tournament, abbrev="EM")
    host = callers["host"][0]
    assert b"No teams yet" in host.get(url("team_list", empty)).content
    for name in ("Zed", "Alpha", "Mid"):
        TeamFactory(league=empty, name=name)
    body = host.get(url("team_list", empty)).content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")


@pytest.mark.sweep
def test_team_list_all_orders_leagues_and_gates_each_league(
    client_for, public_tournament, league, team
):
    page_url = url("team_list_all", league)
    host = client_for("host")
    change(league, name="Ordered A", order=1)
    second = LeagueFactory(tournament=public_tournament, abbrev="LB", name="Ordered B", order=2)
    empty = LeagueFactory(tournament=public_tournament, abbrev="EM", name="Ordered C", order=3)
    rescue = LeagueFactory(
        tournament=public_tournament, abbrev="RS", league_type="rescue", name="Rescue", order=4
    )
    TeamFactory(league=second, name="Beta")
    TeamFactory(league=rescue, name="Rescuers", mentor_name="Rescue Mentor")
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=LeagueFactory(tournament=TournamentFactory()), name="Other-team")
    body = host.get(page_url).content.decode()
    assert body.index("Ordered A") < body.index("Ordered B") < body.index("Ordered C")
    assert body.index("Alpha") < body.index("Beta")
    assert "Other-team" not in body
    # An empty league has its own panel and a New team button (TM-03).
    assert "No teams in this league yet" in body
    hint = f'href="{url("team_create", empty)}?next='
    assert hint in body
    assert hint not in client_for("referee").get(page_url).content.decode()
    for target in (url("team_import", league), url("team_edit", team)):
        assert target in body
    # The sidebar's Teams row links here.
    assert page_url in host.get(f"/t/{league.tournament.slug}/").content.decode()
    # Another sport's committee sees its own league's members and actions only.
    body = client_for("soccer.committee").get(page_url).content.decode()
    assert "Parent Name" in body
    assert "Rescue Mentor" not in body
    assert url("team_create", league) in body
    assert url("team_create", rescue) not in body


@pytest.mark.sweep
def test_roster_loads_contact_details_only_for_visible_leagues(
    client_for, public_tournament, league, team
):
    rescue = LeagueFactory(tournament=public_tournament, league_type="rescue")
    teams = {"soccer": team, "rescue": TeamFactory(league=rescue)}
    for sport, roster_team in teams.items():
        TeamContact.objects.create(
            team=roster_team, name=f"{sport} contact", email=f"{sport}@example.test"
        )
    cases = [
        ("team_list_all", "referee", ()),
        ("team_list", "host", ("soccer",)),
        ("team_list_all", "soccer.committee", ("soccer",)),
        ("team_list_all", "host", ("soccer", "rescue")),
    ]
    contact_team_ids, kind_queries = [], []

    def record_roster_queries(execute, sql, params, many, context):
        if sql.startswith('SELECT "core_teamcontact"."id"'):
            contact_team_ids.append(set(params))
        if sql.startswith('SELECT "core_contactkind"."id"'):
            kind_queries.append(sql)
        return execute(sql, params, many, context)

    for view, role, visible_sports in cases:
        contact_team_ids.clear()
        kind_queries.clear()

        with connection.execute_wrapper(record_roster_queries):
            response = client_for(role).get(url(view, league))

        label = f"{view} as {role}"
        assert response.status_code == 200, label
        expected = [{teams[sport].pk for sport in visible_sports}] if visible_sports else []
        assert contact_team_ids == expected, label
        assert len(kind_queries) == len(expected), label
        for sport in teams:
            assert (f"{sport} contact".encode() in response.content) is (sport in visible_sports), (
                label
            )


@pytest.mark.sweep
def test_team_list_access_follows_the_sport_scope(client_for, client, tournament):
    from core.tests.factories import PersonFactory, RoleAssignmentFactory, RoleFactory

    soccer = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, abbrev="RE", league_type="rescue")
    # Another sport's committee is the public on a league team list.
    committee = client_for("rescue.committee")

    def team_list(caller, league):
        return caller.get(url("team_list", league)).status_code

    assert team_list(committee, soccer) == 404
    assert team_list(committee, rescue) == 200
    # A volunteer keeps their league's team list after a permission role elsewhere.
    person = PersonFactory(tournament=tournament, status="approved", staff_roles=["rescue.judge"])
    RoleAssignmentFactory(person=person, role=RoleFactory(tournament=tournament, league=soccer))
    client.force_login(person.user)
    assert team_list(client, soccer) == 200


@pytest.mark.sweep
def test_create_team_validates_uniqueness(host_client, league, team):
    response = host_client.post(url("team_create", league), {"name": "Robonauts", **BLANK})
    assert response.status_code == 302
    assert response.url == url("team_list", league)
    assert league.teams.filter(name="Robonauts").exists()

    change(team, start_number=7)
    for field, value in (("name", "Goner"), ("start_number", "7")):
        data = {"name": "Second", **BLANK, field: value}
        response = host_client.post(url("team_create", league), data)
        assert response.status_code == 400, field
        assert not league.teams.filter(name="Second").exists(), field
        # Surfaced by validate_unique, not the IntegrityError race fallback.
        errors = " ".join(str(e) for errs in response.context["form"].errors.values() for e in errs)
        assert errors
        assert "name or start_number" not in errors


def test_create_integrity_race_becomes_form_error(host_client, league, monkeypatch):
    from django.db import IntegrityError

    def racing_save(self, *args, **kwargs):
        raise IntegrityError("simulated race")

    monkeypatch.setattr(Team, "save", racing_save)
    response = host_client.post(url("team_create", league), {"name": "X", **BLANK})
    assert response.status_code == 400
    assert "name or start_number" in str(response.context["form"].non_field_errors())


@pytest.mark.sweep
def test_team_edit_saves_and_rejects_collisions_and_foreign_pks(host_client, league, team):
    mine = TeamFactory(
        league=league,
        name="Original",
        mentor_name="Old Mentor",
        mentor_email="old@example.test",
        members="Alice Jr; Bob Jr",
    )
    page_url = url("team_edit", mine)
    collision = host_client.post(
        page_url, {"name": "Goner", "token": team_edit_token(mine), **BLANK}
    )
    assert collision.status_code == 400
    mine.refresh_from_db()
    assert mine.name == "Original"
    response = host_client.post(
        page_url, {"name": "Renamed", "token": team_edit_token(mine), **BLANK}
    )
    assert response.status_code == 302
    mine.refresh_from_db()
    assert mine.name == "Renamed"
    assert (mine.mentor_name, mine.mentor_email, mine.members) == (
        "Old Mentor",
        "old@example.test",
        "Alice Jr; Bob Jr",
    )
    other = TeamFactory(league=LeagueFactory(tournament=league.tournament, abbrev="BB"))
    for name in ("team_edit", "team_delete"):
        assert host_client.get(url(name, league, other)).status_code == 404, name


def test_stale_team_edits_are_blocked_and_keep_the_draft(host_client, host, league, team):
    from auditlog.context import set_actor

    page_url = url("team_edit", team)
    missing = host_client.post(page_url, {**BLANK, "name": "Missing token"})
    assert missing.status_code == 409
    team.refresh_from_db()
    assert team.name == "Goner"

    contact = team.contacts.create(name="Mentor", kind="mentor", email="mentor@example.test")
    opened = host_client.get(page_url).context["form"]["token"].value()
    assert contact.email not in opened
    # A contact edit by someone else blocks the whole team save.
    contact.name = "Edited mentor"
    with set_actor(host):
        contact.save()
    response = host_client.post(
        page_url,
        {
            **BLANK,
            "name": "Draft",
            "token": opened,
            "contacts-TOTAL_FORMS": 1,
            "contacts-INITIAL_FORMS": 1,
            "contacts-0-id": contact.pk,
            "contacts-0-kind": contact.kind,
            "contacts-0-email": contact.email,
            "contacts-0-name": "My mentor",
        },
    )
    assert response.status_code == 409
    assert response.context["contact_formset"][0]["name"].value() == "My mentor"
    editor = host.get_full_name() or str(host)
    assert editor in " ".join(response.context["form"].non_field_errors())
    team.refresh_from_db()
    contact.refresh_from_db()
    assert (team.name, contact.name) == ("Goner", "Edited mentor")

    # A team edit by someone else: a failed save keeps the first token and the draft.
    with set_actor(host):
        change(team, name="Other editor")
    invalid = host_client.post(page_url, {**BLANK, "name": "", "token": opened})
    form = invalid.context["form"]
    assert form.has_error("name")
    assert form["token"].value() == opened
    retry = host_client.post(
        page_url, {**BLANK, "name": "My draft", "token": form["token"].value()}
    )
    assert retry.status_code == 409
    draft = retry.context["form"]
    assert draft["name"].value() == "My draft"
    assert draft["token"].value() == opened
    assert editor in " ".join(draft.non_field_errors())
    team.refresh_from_db()
    assert team.name == "Other editor"


def test_team_delete_confirms_blocks_on_stage_use_then_deletes(host_client, league, team):
    page_url = url("team_delete", team)
    assert host_client.delete(page_url).status_code == 405
    # A stage entry and/or a match blocks the delete and the message names each blocker.
    stage = StageFactory(league=league)
    cases = [  # entered, home, away, named, not named
        (False, True, False, ["plays in one or more matches"], ["entered in one or more stages"]),
        (True, False, True, ["entered in one or more stages", "plays in one or more matches"], []),
    ]
    for entered, home, away, present, absent in cases:
        blocked = TeamFactory(league=league)
        if entered:
            StageEntryFactory(stage=stage, team=blocked)
        if home:
            MatchFactory(stage=stage, home_team=blocked)
        if away:
            MatchFactory(stage=stage, away_team=blocked)
        response = host_client.post(url("team_delete", blocked))
        assert response.status_code == 200
        assert Team.objects.filter(pk=blocked.pk).exists()
        error = response.context["delete_error"]
        assert "cannot be deleted" in response.content.decode()
        assert all(text in error for text in present), error
        assert not any(text in error for text in absent), error
    response = host_client.post(page_url)
    assert response.status_code == 302
    assert response.url == url("team_list", league)
    assert not Team.objects.filter(pk=team.pk).exists()


@pytest.mark.sweep
def test_save_cancel_and_delete_return_to_a_safe_next(host_client, league, team):
    edit = url("team_edit", team)
    delete = url("team_delete", team)
    create = url("team_create", league)
    back = url("team_list_all", league) + "?q=Goner"
    nxt = quote(back)
    # The list's edit link carries the list; the editor passes it on to delete.
    assert f'href="{edit}?next={nxt}"' in host_client.get(back).content.decode()
    page = host_client.get(f"{edit}?next={nxt}").content.decode()
    assert f'href="{delete}?next={nxt}"' in page
    # The editor links the public page, and the new-team page has neither it nor delete.
    schedule = url("team_schedule", team)
    assert f'href="{schedule}">See the team' + "'s public page</a>" in page
    new_page = host_client.get(create).content.decode()
    assert NO_SCHEDULE_BUTTON not in page + new_page
    assert ">Delete</a>" not in new_page
    # Save and Cancel both go back to a safe next.
    for target in (create, edit):
        page = host_client.get(f"{target}?next={nxt}").content.decode()
        assert f'href="{back}">Cancel</a>' in page
        assert f'<input type="hidden" name="next" value="{back}">' in page
    assert host_client.post(create, {"name": "Robonauts", "next": back, **BLANK}).url == back
    saved = host_client.post(
        edit, {"name": "Goner", "token": team_edit_token(team), "next": back, **BLANK}
    )
    assert saved.url == back
    # An unsafe next falls back to the league's list.
    unsafe = "https://evil.example/"
    page = host_client.get(f"{edit}?next={unsafe}").content.decode()
    assert f'href="{url("team_list", league)}">Cancel</a>' in page
    saved = host_client.post(
        edit, {"name": "Goner", "token": team_edit_token(team), "next": unsafe, **BLANK}
    )
    assert saved.url == url("team_list", league)
    # edit -> delete -> Cancel -> delete still returns to the filtered list.
    edit_page = host_client.get(f"{edit}?next={nxt}").content.decode()
    delete_link = html.unescape(
        re.search(rf'href="({re.escape(delete)}[^"]*)"', edit_page).group(1)
    )
    confirm = host_client.get(delete_link).content.decode()
    cancel = html.unescape(re.search(r'href="([^"]+)">Cancel<', confirm).group(1))
    assert cancel.startswith(edit)
    again = host_client.get(cancel).content.decode()
    delete_again = html.unescape(re.search(rf'href="({re.escape(delete)}[^"]*)"', again).group(1))
    assert host_client.post(delete_again).url == back
    assert not Team.objects.filter(pk=team.pk).exists()
