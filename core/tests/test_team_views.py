"""Team roster (per-league and tournament-wide) and CRUD views."""

import html
import re
from urllib.parse import quote

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse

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
from tests.helpers import team_edit_token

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


def _url(name, league, **kwargs):
    return reverse(
        f"tournament:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, **kwargs},
    )


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Goner", mentor_name="Parent Name")


NO_SCHEDULE_BUTTON = "Public team schedule"


def _tournament_url(name, league):
    return reverse(f"tournament:{name}", kwargs={"slug": league.tournament.slug})


def _roster_url(name, league):
    return _url(name, league) if name == "team_list" else _tournament_url(name, league)


def _links_volunteer(tournament):
    from core.tests.factories import PersonFactory

    user = UserFactory()
    PersonFactory(tournament=tournament, user=user)
    client = Client()
    client.force_login(user)
    return client


def test_rosters_gate_members_and_actions_per_caller(client_for, public_tournament, league, team):
    """One world, every caller on both rosters: member fields and host chrome per role, the
    name links to the schedule with no schedule button, no row delete button, ordering."""
    other = TeamFactory(league=league, name="Other")
    contact_user = UserFactory()
    TeamContact.objects.create(team=other, email=contact_user.email, kind="mentor")
    contact = Client()
    contact.force_login(contact_user)
    # (caller, sees member fields or None when nobody asserts it): a referee is the low role
    # (not a public page).
    callers = {
        "referee": (client_for("referee"), False),
        "soccer.committee": (client_for("soccer.committee"), None),
        "host": (client_for("host"), True),
        "linked volunteer": (_links_volunteer(public_tournament), None),
        "team contact": (contact, None),
    }
    for view in ("team_list", "team_list_all"):
        url = _roster_url(view, league)
        for role, (caller, sees_members) in callers.items():
            body = caller.get(url).content.decode()
            label = f"{view} as {role}"
            assert "Goner" in body, label
            if sees_members is not None:
                assert ("Parent Name" in body) is sees_members, label
            assert NO_SCHEDULE_BUTTON not in body, label
            if role in ("referee", "linked volunteer", "team contact"):
                # nothing left for them to do in a row
                assert ">Actions</th>" not in body, label
            for row_team in (team, other):
                schedule = _url("team_schedule", league, team_pk=row_team.pk)
                assert f'href="{schedule}">{row_team.name}</a>' in body, label
            assert _url("team_delete", league, pk=team.pk) not in body, label
            if role == "host":
                assert _url("team_edit", league, pk=team.pk) in body, label
    body = callers["host"][0].get(_url("team_list", league)).content.decode()
    assert "New team" in body and "Import CSV" in body
    assert f"Teams — {league.name} " in body
    assert f'<span class="small text-muted">{league.abbrev}</span>' in body
    referee_body = callers["referee"][0].get(_url("team_list", league)).content.decode()
    assert "New team" not in referee_body and "Import CSV" not in referee_body

    empty = LeagueFactory(tournament=public_tournament, abbrev="EM")
    host = callers["host"][0]
    assert b"No teams yet" in host.get(_url("team_list", empty)).content
    for name in ("Zed", "Alpha", "Mid"):
        TeamFactory(league=empty, name=name)
    body = host.get(_url("team_list", empty)).content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")


def test_team_list_all_orders_leagues_and_gates_each_league(
    client_for, public_tournament, league, team
):
    url = _tournament_url("team_list_all", league)
    host = client_for("host")
    league.name, league.order = "Ordered A", 1
    league.save()
    second = LeagueFactory(tournament=public_tournament, abbrev="LB", name="Ordered B", order=2)
    empty = LeagueFactory(tournament=public_tournament, abbrev="EM", name="Ordered C", order=3)
    rescue = LeagueFactory(
        tournament=public_tournament, abbrev="RS", league_type="rescue", name="Rescue", order=4
    )
    TeamFactory(league=second, name="Beta")
    TeamFactory(league=rescue, name="Rescuers", mentor_name="Rescue Mentor")
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=LeagueFactory(tournament=TournamentFactory()), name="Other-team")
    body = host.get(url).content.decode()
    assert body.index("Ordered A") < body.index("Ordered B") < body.index("Ordered C")
    assert body.index("Alpha") < body.index("Beta")
    assert "Other-team" not in body
    # An empty league has its own panel and a New team button (TM-03).
    assert "No teams in this league yet" in body
    hint = f'href="{_url("team_create", empty)}?next='
    assert hint in body
    assert hint not in client_for("referee").get(url).content.decode()
    for target in (_url("team_import", league), _url("team_edit", league, pk=team.pk)):
        assert target in body
    # The sidebar's Teams row links here.
    assert url in host.get(f"/t/{league.tournament.slug}/").content.decode()
    # Another sport's committee sees its own league's members and actions only.
    body = client_for("soccer.committee").get(url).content.decode()
    assert "Parent Name" in body
    assert "Rescue Mentor" not in body
    assert _url("team_create", league) in body
    assert _url("team_create", rescue) not in body


def test_team_list_all_empty_state_and_filter_bar_actions(client_for, tournament):
    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    create_league = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    host, referee = client_for("host"), client_for("referee")
    # No league: a "Create a league" link for hosts only.
    body = host.get(url).content.decode()
    assert f'href="{create_league}"' in body
    assert f'href="{create_league}"' not in referee.get(url).content.decode()
    # One "New <league> team" link per league instead.
    one = LeagueFactory(tournament=tournament, abbrev="ONE")
    body = host.get(url).content.decode()
    target = _url("team_create", one)
    assert f'href="{target}' in body
    assert f'href="{create_league}"' not in body
    assert f'href="{target}' not in referee.get(url).content.decode()
    # Page actions sit in the filter bar: one league a plain link, two or more the picker.
    bar = body[body.index('class="fbar') : body.index("fbar-actions")]
    actions = body[body.index("fbar-actions") : body.index("</form>", body.index("fbar-actions"))]
    assert "Contact kinds" in actions and "Contact kinds" not in bar
    assert f'href="{target}?next=' in actions
    assert "data-new-team-picker" not in actions
    LeagueFactory(tournament=tournament, abbrev="TWO")
    assert "data-new-team-picker" in host.get(url).content.decode()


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
        ("team_list", "referee", ()),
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
        kwargs = {"slug": public_tournament.slug}
        if view == "team_list":
            kwargs["abbrev"] = league.abbrev
        contact_team_ids.clear()
        kind_queries.clear()

        with connection.execute_wrapper(record_roster_queries):
            response = client_for(role).get(reverse(f"tournament:{view}", kwargs=kwargs))

        label = f"{view} as {role}"
        assert response.status_code == 200, label
        expected = [{teams[sport].pk for sport in visible_sports}] if visible_sports else []
        assert contact_team_ids == expected, label
        assert len(kind_queries) == len(expected), label
        for sport in teams:
            assert (f"{sport} contact".encode() in response.content) is (sport in visible_sports), (
                label
            )


def test_team_list_access_follows_the_sport_scope(client_for, client, tournament):
    from core.tests.factories import PersonFactory, RoleAssignmentFactory, RoleFactory

    soccer = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, abbrev="RE", league_type="rescue")
    # Another sport's committee is the public on a league team list.
    committee = client_for("rescue.committee")

    def team_list(caller, league):
        return caller.get(_url("team_list", league)).status_code

    assert team_list(committee, soccer) == 404
    assert team_list(committee, rescue) == 200
    # A volunteer keeps their league's team list after a permission role elsewhere.
    person = PersonFactory(tournament=tournament, status="approved", staff_roles=["rescue.judge"])
    RoleAssignmentFactory(person=person, role=RoleFactory(tournament=tournament, league=soccer))
    client.force_login(person.user)
    assert team_list(client, soccer) == 200


def test_create_team_validates_uniqueness(host_client, league, team):
    response = host_client.post(_url("team_create", league), {"name": "Robonauts", **BLANK})
    assert response.status_code == 302
    assert response.url == _url("team_list", league)
    assert league.teams.filter(name="Robonauts").exists()

    team.start_number = 7
    team.save()
    for field, value in (("name", "Goner"), ("start_number", "7")):
        data = {"name": "Second", **BLANK, field: value}
        response = host_client.post(_url("team_create", league), data)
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
    response = host_client.post(_url("team_create", league), {"name": "X", **BLANK})
    assert response.status_code == 400
    assert "name or start_number" in str(response.context["form"].non_field_errors())


def test_team_edit_saves_and_rejects_collisions_and_foreign_pks(host_client, league, team):
    mine = TeamFactory(
        league=league,
        name="Original",
        mentor_name="Old Mentor",
        mentor_email="old@example.test",
        members="Alice Jr; Bob Jr",
    )
    url = _url("team_edit", league, pk=mine.pk)
    assert b"Original" in host_client.get(url).content
    collision = host_client.post(url, {"name": "Goner", "token": team_edit_token(mine), **BLANK})
    assert collision.status_code == 400
    mine.refresh_from_db()
    assert mine.name == "Original"
    response = host_client.post(url, {"name": "Renamed", "token": team_edit_token(mine), **BLANK})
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
        assert host_client.get(_url(name, league, pk=other.pk)).status_code == 404, name


def test_stale_team_edits_are_blocked_and_keep_the_draft(host_client, host, league, team):
    from auditlog.context import set_actor

    url = _url("team_edit", league, pk=team.pk)
    missing = host_client.post(url, {**BLANK, "name": "Missing token"})
    assert missing.status_code == 409
    team.refresh_from_db()
    assert team.name == "Goner"

    contact = team.contacts.create(name="Mentor", kind="mentor", email="mentor@example.test")
    opened = host_client.get(url).context["form"]["token"].value()
    assert contact.email not in opened
    # A contact edit by someone else blocks the whole team save.
    contact.name = "Edited mentor"
    with set_actor(host):
        contact.save()
    response = host_client.post(
        url,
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
        team.name = "Other editor"
        team.save()
    invalid = host_client.post(url, {**BLANK, "name": "", "token": opened})
    form = invalid.context["form"]
    assert form.has_error("name")
    assert form["token"].value() == opened
    retry = host_client.post(url, {**BLANK, "name": "My draft", "token": form["token"].value()})
    assert retry.status_code == 409
    draft = retry.context["form"]
    assert draft["name"].value() == "My draft"
    assert draft["token"].value() == opened
    assert editor in " ".join(draft.non_field_errors())
    team.refresh_from_db()
    assert team.name == "Other editor"


def test_team_delete_confirms_blocks_on_stage_use_then_deletes(host_client, league, team):
    url = _url("team_delete", league, pk=team.pk)
    assert b"Goner" in host_client.get(url).content
    assert host_client.delete(url).status_code == 405
    # A stage entry and/or a match blocks the delete and the message names each blocker.
    stage = StageFactory(league=league)
    cases = [  # entered, home, away, named, not named
        (False, True, False, ["plays in one or more matches"], ["entered in one or more stages"]),
        (False, False, True, ["plays in one or more matches"], ["entered in one or more stages"]),
        (True, True, False, ["entered in one or more stages", "plays in one or more matches"], []),
    ]
    for entered, home, away, present, absent in cases:
        blocked = TeamFactory(league=league)
        if entered:
            StageEntryFactory(stage=stage, team=blocked)
        if home:
            MatchFactory(stage=stage, home_team=blocked)
        if away:
            MatchFactory(stage=stage, away_team=blocked)
        response = host_client.post(_url("team_delete", league, pk=blocked.pk))
        assert response.status_code == 200
        assert Team.objects.filter(pk=blocked.pk).exists()
        error = response.context["delete_error"]
        assert "cannot be deleted" in response.content.decode()
        assert all(text in error for text in present), error
        assert not any(text in error for text in absent), error
    response = host_client.post(url)
    assert response.status_code == 302
    assert response.url == _url("team_list", league)
    assert not Team.objects.filter(pk=team.pk).exists()


def test_save_cancel_and_delete_return_to_a_safe_next(host_client, league, team):
    edit = _url("team_edit", league, pk=team.pk)
    delete = _url("team_delete", league, pk=team.pk)
    create = _url("team_create", league)
    back = _tournament_url("team_list_all", league) + "?q=Goner"
    nxt = quote(back)
    # The list's edit link carries the list; the editor passes it on to delete.
    assert f'href="{edit}?next={nxt}"' in host_client.get(back).content.decode()
    page = host_client.get(f"{edit}?next={nxt}").content.decode()
    assert f'href="{delete}?next={nxt}"' in page
    # The editor links the public page, and the new-team page has neither it nor delete.
    schedule = _url("team_schedule", league, team_pk=team.pk)
    assert f'href="{schedule}">See the team' + "'s public page</a>" in page
    assert host_client.get(schedule).status_code == 200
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
    assert f'href="{_url("team_list", league)}">Cancel</a>' in page
    saved = host_client.post(
        edit, {"name": "Goner", "token": team_edit_token(team), "next": unsafe, **BLANK}
    )
    assert saved.url == _url("team_list", league)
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
    assert f'href="{edit}">Cancel</a>' in host_client.get(delete).content.decode()
    assert host_client.post(delete_again).url == back
    assert not Team.objects.filter(pk=team.pk).exists()
