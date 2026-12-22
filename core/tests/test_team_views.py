"""Team roster (per-league and tournament-wide) and CRUD views."""

import html
import re
from urllib.parse import quote

import pytest
from django.db import connection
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
from tests.helpers import give_permission, team_edit_token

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


@pytest.mark.parametrize(
    "role, sees_members, sees_host_chrome",
    # Not a public page (core.mixins.PUBLIC_PAGES): a linked referee is the low role.
    [("referee", False, False), ("host", True, True)],
)
def test_list_gates_member_fields_and_host_chrome(
    client_for, public_tournament, league, team, role, sees_members, sees_host_chrome
):
    body = client_for(role).get(_url("team_list", league)).content
    assert b"Goner" in body
    assert (b"Parent Name" in body) is sees_members
    assert (b"New team" in body) is sees_host_chrome
    assert (b"Import CSV" in body) is sees_host_chrome


def test_list_heading_names_the_league_and_keeps_its_code_small(client_for, league, team):
    body = client_for("host").get(_url("team_list", league)).content.decode()
    assert f"Teams — {league.name} " in body
    assert f'<span class="small text-muted">{league.abbrev}</span>' in body


def test_list_is_alphabetical_with_empty_state(client_for, league):
    host = client_for("host")
    assert b"No teams yet" in host.get(_url("team_list", league)).content
    for name in ("Zed", "Alpha", "Mid"):
        TeamFactory(league=league, name=name)
    body = host.get(_url("team_list", league)).content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")


def test_list_all_access_and_content(client_for, league):
    url = reverse("tournament:team_list_all", kwargs={"slug": league.tournament.slug})
    # An empty league has its own panel and button (TM-03).
    assert b"No teams in this league yet" in client_for("host").get(url).content

    league.name, league.order = "First", 1
    league.save()
    second = LeagueFactory(tournament=league.tournament, abbrev="LB", name="Second", order=2)
    TeamFactory(league=second, name="Beta")
    TeamFactory(league=league, name="Alpha")
    TeamFactory(league=LeagueFactory(tournament=TournamentFactory()), name="Other-team")
    body = client_for("host").get(url).content.decode()
    assert body.index("First") < body.index("Second")
    assert body.index("Alpha") < body.index("Beta")
    assert "Other-team" not in body
    # The sidebar's Teams row links here.
    assert url in client_for("host").get(f"/t/{league.tournament.slug}/").content.decode()


@pytest.mark.parametrize("abbrevs", [[], ["IR", "VIS"]])
def test_list_all_empty_state_links_hosts_to_the_next_step(client_for, tournament, abbrevs):
    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    create_league = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    # One "New <league> team" link per league, or "Create a league" when there are none.
    targets = [
        _url("team_create", LeagueFactory(tournament=tournament, abbrev=abbrev))
        for abbrev in abbrevs
    ] or [create_league]
    body = client_for("host").get(url).content.decode()
    assert all(f'href="{target}' in body for target in targets)
    assert (f'href="{create_league}"' in body) is not bool(abbrevs)
    scorer_body = client_for("referee").get(url).content.decode()
    assert not any(f'href="{target}' in scorer_body for target in targets)


def test_list_all_low_role_hides_member_fields(client_for, public_tournament, league, team):
    url = reverse("tournament:team_list_all", kwargs={"slug": public_tournament.slug})
    body = client_for("referee").get(url).content
    assert b"Goner" in body
    assert b"Parent Name" not in body


def test_list_all_gates_members_and_chrome_per_league(client, public_tournament, league, team):
    rescue = LeagueFactory(tournament=public_tournament, abbrev="RS", league_type="rescue")
    TeamFactory(league=rescue, name="Rescuers", mentor_name="Rescue Mentor")
    committee = UserFactory()
    give_permission(committee, public_tournament, "soccer.committee")
    client.force_login(committee)
    url = reverse("tournament:team_list_all", kwargs={"slug": public_tournament.slug})
    body = client.get(url).content.decode()
    assert "Parent Name" in body
    assert "Rescue Mentor" not in body
    assert _url("team_create", league) in body
    assert _url("team_create", rescue) not in body


@pytest.mark.parametrize(
    ("view", "role", "visible_sports"),
    [
        ("team_list", "referee", ()),
        ("team_list_all", "referee", ()),
        ("team_list", "host", ("soccer",)),
        ("team_list_all", "soccer.committee", ("soccer",)),
        ("team_list_all", "host", ("soccer", "rescue")),
    ],
)
def test_roster_loads_contact_details_only_for_visible_leagues(
    client_for, public_tournament, league, team, view, role, visible_sports
):
    rescue = LeagueFactory(tournament=public_tournament, league_type="rescue")
    teams = {"soccer": team, "rescue": TeamFactory(league=rescue)}
    for sport, roster_team in teams.items():
        TeamContact.objects.create(
            team=roster_team, name=f"{sport} contact", email=f"{sport}@example.test"
        )
    kwargs = {"slug": public_tournament.slug}
    if view == "team_list":
        kwargs["abbrev"] = league.abbrev
    client = client_for(role)
    contact_team_ids, kind_queries = [], []

    def record_roster_queries(execute, sql, params, many, context):
        if sql.startswith('SELECT "core_teamcontact"."id"'):
            contact_team_ids.append(set(params))
        if sql.startswith('SELECT "core_contactkind"."id"'):
            kind_queries.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(record_roster_queries):
        response = client.get(reverse(f"tournament:{view}", kwargs=kwargs))

    assert response.status_code == 200
    expected_contact_queries = (
        [{teams[sport].pk for sport in visible_sports}] if visible_sports else []
    )
    assert contact_team_ids == expected_contact_queries
    assert len(kind_queries) == len(expected_contact_queries)
    for sport in teams:
        assert (f"{sport} contact".encode() in response.content) is (sport in visible_sports)


def test_list_all_host_gets_league_chrome_and_hint(client_for, public_tournament, league, team):
    url = reverse("tournament:team_list_all", kwargs={"slug": public_tournament.slug})
    body = client_for("host").get(url).content.decode()
    assert _url("team_create", league) in body
    assert _url("team_import", league) in body
    assert _url("team_edit", league, pk=team.pk) in body
    Team.objects.all().delete()
    # The empty league keeps its New team button, and the page-level picker lists it too
    # (see the empty-state test).
    hint = f'href="{_url("team_create", league)}?next='
    assert hint in client_for("host").get(url).content.decode()
    assert hint not in client_for("referee").get(url).content.decode()


def test_create_happy_path(host_client, league):
    response = host_client.post(_url("team_create", league), {"name": "Robonauts", **BLANK})
    assert response.status_code == 302
    assert response.url == _url("team_list", league)
    assert league.teams.filter(name="Robonauts").exists()


@pytest.mark.parametrize("field, value", [("name", "Goner"), ("start_number", "7")])
def test_create_duplicate_caught_by_validate_unique(host_client, league, team, field, value):
    team.start_number = 7
    team.save()
    data = {"name": "Second", **BLANK, field: value}
    response = host_client.post(_url("team_create", league), data)
    assert response.status_code == 400
    assert league.teams.count() == 1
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


def test_update_prefills_and_saves(host_client, league):
    team = TeamFactory(
        league=league,
        name="Original",
        mentor_name="Old Mentor",
        mentor_email="old@example.test",
        members="Alice Jr; Bob Jr",
    )
    url = _url("team_edit", league, pk=team.pk)
    assert b"Original" in host_client.get(url).content
    response = host_client.post(url, {"name": "Renamed", "token": team_edit_token(team), **BLANK})
    assert response.status_code == 302
    team.refresh_from_db()
    assert team.name == "Renamed"
    assert (team.mentor_name, team.mentor_email, team.members) == (
        "Old Mentor",
        "old@example.test",
        "Alice Jr; Bob Jr",
    )


def test_failed_team_edit_keeps_the_first_token_and_the_draft(host_client, host, league, team):
    from auditlog.context import set_actor

    url = _url("team_edit", league, pk=team.pk)
    opened = host_client.get(url).context["form"]["token"].value()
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
    assert (host.get_full_name() or str(host)) in " ".join(draft.non_field_errors())
    team.refresh_from_db()
    assert team.name == "Other editor"


def test_a_contact_edit_blocks_the_whole_stale_team_save(host_client, host, league, team):
    from auditlog.context import set_actor

    contact = team.contacts.create(name="Mentor", kind="mentor", email="mentor@example.test")
    url = _url("team_edit", league, pk=team.pk)
    opened = host_client.get(url).context["form"]["token"].value()
    assert contact.email not in opened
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
    assert (host.get_full_name() or str(host)) in " ".join(
        response.context["form"].non_field_errors()
    )
    team.refresh_from_db()
    contact.refresh_from_db()
    assert (team.name, contact.name) == ("Goner", "Edited mentor")


def test_a_team_edit_needs_the_original_snapshot(host_client, league, team):
    url = _url("team_edit", league, pk=team.pk)
    response = host_client.post(url, {**BLANK, "name": "Missing token"})
    assert response.status_code == 409
    team.refresh_from_db()
    assert team.name == "Goner"


def test_update_collision_rerenders(host_client, league, team):
    mine = TeamFactory(league=league, name="Mine")
    response = host_client.post(
        _url("team_edit", league, pk=mine.pk),
        {"name": "Goner", "token": team_edit_token(mine), **BLANK},
    )
    assert response.status_code == 400
    mine.refresh_from_db()
    assert mine.name == "Mine"


@pytest.mark.parametrize("name", ["team_edit", "team_delete"])
def test_pk_from_another_league_404s(host_client, league, name):
    other = TeamFactory(league=LeagueFactory(tournament=league.tournament, abbrev="BB"))
    assert host_client.get(_url(name, league, pk=other.pk)).status_code == 404


def test_delete_confirms_then_deletes(host_client, league, team):
    url = _url("team_delete", league, pk=team.pk)
    assert b"Goner" in host_client.get(url).content
    assert host_client.delete(url).status_code == 405
    response = host_client.post(url)
    assert response.status_code == 302
    assert response.url == _url("team_list", league)
    assert not Team.objects.filter(pk=team.pk).exists()


def test_delete_page_cancels_back_to_the_editor_and_returns_to_next(host_client, league, team):
    url = _url("team_delete", league, pk=team.pk)
    page = host_client.get(f"{url}?next=/t/x/teams/%3Fq%3Dab").content.decode()
    edit = _url("team_edit", league, pk=team.pk)
    assert f'href="{edit}?next=%2Ft%2Fx%2Fteams%2F%3Fq%3Dab">Cancel</a>' in page
    bare = host_client.get(url).content.decode()
    assert f'href="{edit}">Cancel</a>' in bare
    assert host_client.post(f"{url}?next=/t/x/teams/%3Fq%3Dab").url == "/t/x/teams/?q=ab"
    assert not Team.objects.filter(pk=team.pk).exists()


def test_edit_links_carry_the_list_and_the_editor_passes_it_to_delete(host_client, league, team):
    list_url = _tournament_url("team_list_all", league) + "?q=Goner"
    edit = _url("team_edit", league, pk=team.pk)
    nxt = quote(list_url)
    assert f'href="{edit}?next={nxt}"' in host_client.get(list_url).content.decode()
    page = host_client.get(f"{edit}?next={nxt}").content.decode()
    assert f'href="{_url("team_delete", league, pk=team.pk)}?next={quote(list_url)}"' in page


def test_delete_blocked_by_stage_entry(host_client, league, team):
    StageEntryFactory(stage=StageFactory(league=league), team=team)
    response = host_client.post(_url("team_delete", league, pk=team.pk))
    assert response.status_code == 200
    assert b"cannot be deleted" in response.content
    assert Team.objects.filter(pk=team.pk).exists()


def _busy(league, team, entered, home, away):
    stage = StageFactory(league=league)
    if entered:
        StageEntryFactory(stage=stage, team=team)
    if home:
        MatchFactory(stage=stage, home_team=team)
    if away:
        MatchFactory(stage=stage, away_team=team)


@pytest.mark.parametrize(
    "entered, home, away, present, absent",
    [
        (False, True, False, ["plays in one or more matches"], ["entered in one or more stages"]),
        (False, False, True, ["plays in one or more matches"], ["entered in one or more stages"]),
        (
            True,
            True,
            False,
            ["entered in one or more stages", "plays in one or more matches"],
            [],
        ),
    ],
)
def test_delete_blocked_message_names_the_blockers(
    host_client, league, team, entered, home, away, present, absent
):
    _busy(league, team, entered, home, away)
    response = host_client.post(_url("team_delete", league, pk=team.pk))
    assert response.status_code == 200
    assert Team.objects.filter(pk=team.pk).exists()
    error = response.context["delete_error"]
    assert all(text in error for text in present)
    assert not any(text in error for text in absent)


NO_SCHEDULE_BUTTON = "Public team schedule"


def _links_volunteer(client, tournament):
    from core.tests.factories import PersonFactory

    user = UserFactory()
    PersonFactory(tournament=tournament, user=user)
    client.force_login(user)
    return client


@pytest.mark.parametrize("role", ["referee", "soccer.committee", "host", "linked_volunteer"])
@pytest.mark.parametrize("name", ["team_list", "team_list_all"])
def test_lists_link_the_team_name_to_its_schedule_with_no_schedule_button(
    client, client_for, public_tournament, league, team, role, name
):
    """The name is the one way to the public team page; staff get no second button for it."""
    other = TeamFactory(league=league, name="Other")
    url = _url(name, league) if name == "team_list" else _tournament_url(name, league)
    caller = (
        _links_volunteer(client, public_tournament)
        if role == "linked_volunteer"
        else client_for(role)
    )
    body = caller.get(url).content.decode()
    assert NO_SCHEDULE_BUTTON not in body
    if role in ("referee", "linked_volunteer"):  # nothing left for them to do in a row
        assert ">Actions</th>" not in body
    for row_team in (team, other):
        schedule = _url("team_schedule", league, team_pk=row_team.pk)
        assert f'href="{schedule}">{row_team.name}</a>' in body


def test_teams_page_actions_sit_in_the_filter_bar(host_client, tournament):
    one = LeagueFactory(tournament=tournament, abbrev="ONE")
    url = reverse("tournament:team_list_all", kwargs={"slug": tournament.slug})
    body = host_client.get(url).content.decode()
    bar = body[body.index('class="fbar') : body.index("fbar-actions")]
    actions = body[body.index("fbar-actions") : body.index("</form>", body.index("fbar-actions"))]
    assert "Contact kinds" in actions and "Contact kinds" not in bar
    # one league: a plain link; two or more: the picker
    assert f'href="{_url("team_create", one)}?next=' in actions
    assert "data-new-team-picker" not in actions
    LeagueFactory(tournament=tournament, abbrev="TWO")
    assert "data-new-team-picker" in host_client.get(url).content.decode()


@pytest.mark.parametrize("name", ["team_list", "team_list_all"])
def test_team_rows_have_no_delete_button(host_client, league, team, name):
    url = _url(name, league) if name == "team_list" else _tournament_url(name, league)
    body = host_client.get(url).content.decode()
    assert _url("team_edit", league, pk=team.pk) in body
    assert _url("team_delete", league, pk=team.pk) not in body


@pytest.mark.parametrize("name", ["team_list", "team_list_all"])
def test_lists_keep_non_staff_on_the_team_name_link(client, public_tournament, league, team, name):
    """A linked non-staff caller (a team contact: the public gets a 404 here,
    core.mixins.PUBLIC_PAGES) gets no Actions column; the name links to
    the schedule."""
    user = UserFactory()
    TeamContact.objects.create(team=team, email=user.email, kind="mentor")
    client.force_login(user)
    url = _url(name, league) if name == "team_list" else _tournament_url(name, league)
    body = client.get(url).content.decode()
    assert NO_SCHEDULE_BUTTON not in body
    assert ">Actions</th>" not in body
    assert f'href="{_url("team_schedule", league, team_pk=team.pk)}"' in body


def test_team_editor_links_the_public_page_and_ends_with_delete(host_client, league, team):
    body = host_client.get(_url("team_edit", league, pk=team.pk)).content.decode()
    schedule = _url("team_schedule", league, team_pk=team.pk)
    assert f'href="{schedule}">See the team' + "'s public page</a>" in body
    assert NO_SCHEDULE_BUTTON not in body
    delete = _url("team_delete", league, pk=team.pk)
    teams_page = quote(_tournament_url("team_list_all", league))
    assert f'href="{delete}?next={teams_page}"' in body
    assert host_client.get(schedule).status_code == 200


def test_new_team_page_has_no_schedule_link_or_delete(host_client, league):
    body = host_client.get(_url("team_create", league)).content.decode()
    assert NO_SCHEDULE_BUTTON not in body
    assert ">Delete</a>" not in body


def _tournament_url(name, league):
    return reverse(f"tournament:{name}", kwargs={"slug": league.tournament.slug})


def test_another_sports_committee_is_the_public_on_a_league_team_list(client_for, tournament):
    soccer = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    rescue = LeagueFactory(tournament=tournament, abbrev="RE", league_type="rescue")
    client = client_for("rescue.committee")

    def team_list(league):
        kwargs = {"slug": tournament.slug, "abbrev": league.abbrev}
        return client.get(reverse("tournament:team_list", kwargs=kwargs)).status_code

    assert team_list(soccer) == 404
    assert team_list(rescue) == 200


def test_a_volunteer_keeps_their_league_team_list_after_a_permission_role_elsewhere(
    client, tournament
):
    from core.tests.factories import PersonFactory, RoleAssignmentFactory, RoleFactory

    soccer = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    person = PersonFactory(tournament=tournament, status="approved", staff_roles=["rescue.judge"])
    runner = RoleFactory(tournament=tournament, league=soccer, name="Runner")
    RoleAssignmentFactory(person=person, role=runner)
    client.force_login(person.user)

    kwargs = {"slug": tournament.slug, "abbrev": soccer.abbrev}
    assert client.get(reverse("tournament:team_list", kwargs=kwargs)).status_code == 200


def test_list_edit_delete_cancel_delete_still_returns_to_the_filtered_list(
    host_client, league, team
):
    list_url = _tournament_url("team_list_all", league) + "?q=Goner"
    edit = _url("team_edit", league, pk=team.pk)
    delete = _url("team_delete", league, pk=team.pk)
    edit_page = host_client.get(f"{edit}?next={quote(list_url)}").content.decode()
    delete_link = html.unescape(
        re.search(rf'href="({re.escape(delete)}[^"]*)"', edit_page).group(1)
    )
    confirm = host_client.get(delete_link).content.decode()
    cancel = html.unescape(re.search(r'href="([^"]+)">Cancel<', confirm).group(1))
    assert cancel.startswith(edit)
    again = host_client.get(cancel).content.decode()
    delete_again = html.unescape(re.search(rf'href="({re.escape(delete)}[^"]*)"', again).group(1))
    assert host_client.post(delete_again).url == list_url


def test_save_and_cancel_go_back_to_a_safe_next(host_client, league, team):
    back = _tournament_url("team_list_all", league) + "?q=Goner"
    nxt = quote(back)
    for page in (_url("team_create", league), _url("team_edit", league, pk=team.pk)):
        html_ = host_client.get(f"{page}?next={nxt}").content.decode()
        assert f'href="{back}">Cancel</a>' in html_
        assert f'<input type="hidden" name="next" value="{back}">' in html_
    created = host_client.post(
        _url("team_create", league), {"name": "Robonauts", "next": back, **BLANK}
    )
    assert created.url == back
    saved = host_client.post(
        _url("team_edit", league, pk=team.pk),
        {"name": "Goner", "token": team_edit_token(team), "next": back, **BLANK},
    )
    assert saved.url == back


def test_save_and_cancel_ignore_an_unsafe_next(host_client, league, team):
    edit = _url("team_edit", league, pk=team.pk)
    page = host_client.get(f"{edit}?next=https://evil.example/").content.decode()
    assert f'href="{_url("team_list", league)}">Cancel</a>' in page
    saved = host_client.post(
        edit,
        {"name": "Goner", "token": team_edit_token(team), "next": "https://evil.example/", **BLANK},
    )
    assert saved.url == _url("team_list", league)
