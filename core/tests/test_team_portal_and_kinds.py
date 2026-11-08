"""W3-E2 / E3: the team portal link that exists with the team, the red person-change
confirmation, the page-level New team, and the editable contact kinds."""

from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils.timezone import now

from core import audience as aud
from core import contact_kinds
from core.models import ContactKind, Team
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from core.tests.test_team_contact_messaging import _contact, _edit_url, _post

pytestmark = pytest.mark.django_db


@pytest.fixture
def team(league):
    return TeamFactory(league=league, name="Robo Wolves")


def _slug(tournament):
    return {"slug": tournament.slug}


# --- E2: the portal link exists with the team -----------------------------------------------


def test_every_team_has_its_own_private_link_from_the_start(tournament):
    teams = [
        TeamFactory(league=LeagueFactory(tournament=tournament, league_type=kind))
        for kind in ("soccer", "rescue", "onstage")
    ]
    tokens = {t.portal_token for t in teams}
    assert len(tokens) == 3 and all(len(t) >= 40 for t in tokens)


@pytest.mark.parametrize("kind", ["soccer", "rescue", "onstage"])
def test_the_teams_page_offers_open_copy_regenerate_and_no_create(host_client, tournament, kind):
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type=kind))
    page = host_client.get(reverse("tournament:team_list_all", kwargs=_slug(tournament)))
    body = page.content.decode()
    assert "Open team portal page" in body and 'target="_blank"' in body
    assert "Copy portal link" in body and "data-copy-portal-link" in body
    assert f"/team/{team.pk}/" in body
    assert "Regenerate link" in body
    assert "Create portal link" not in body


def test_showing_pages_writes_nothing(host_client, tournament):
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    before = (LogEntry.objects.count(), Team.objects.get(pk=team.pk).portal_token)
    for name in ("team_list_all",):
        host_client.get(reverse(f"tournament:{name}", kwargs=_slug(tournament)))
    host_client.get(
        reverse(
            "tournament:team_edit",
            kwargs={**_slug(tournament), "abbrev": team.league.abbrev, "pk": team.pk},
        )
    )
    assert (LogEntry.objects.count(), Team.objects.get(pk=team.pk).portal_token) == before
    from rescue.models import RescueTeamProfile

    assert not RescueTeamProfile.objects.filter(team=team).exists()


def test_a_new_link_works_without_any_profile_and_the_old_one_stops_after_regenerate(
    host_client, client, tournament
):
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    old = team.portal_token
    home = reverse(
        "materials:team_portal_home",
        kwargs={**_slug(tournament), "team_pk": team.pk, "token": old},
    )
    assert client.get(home).status_code == 200
    url = reverse("rescue:team_portal_regenerate", kwargs={**_slug(tournament), "team_pk": team.pk})
    assert host_client.post(url).status_code == 302
    team.refresh_from_db()
    assert team.portal_token != old
    assert client.get(home).status_code == 404
    entry = LogEntry.objects.get_for_object(team).filter(action=LogEntry.Action.UPDATE).latest("pk")
    assert old not in str(entry.changes) and team.portal_token not in str(entry.changes)
    assert entry.changes["portal_token"] == ["[redacted]", "[redacted]"]


def test_the_my_teams_card_opens_the_portal_of_every_kind_of_team(client, user, tournament):
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="onstage"))
    team.contacts.create(email=user.email, kind="mentor")
    client.force_login(user)
    body = client.get(reverse("core:my_teams")).content.decode()
    assert "Open team portal" in body and f"/team/{team.pk}/account/" in body


# --- E2: the red confirmation when the person changes -----------------------------------------


def _changed_person_row(contact, **extra):
    return {
        "id": str(contact.pk),
        "kind": "mentor",
        "name": "New",
        "email": "new@example.test",
        **extra,
    }


def test_a_new_person_with_a_phone_asks_in_red_then_saves_with_the_consent_cleared(
    host_client, team
):
    old = now() - timedelta(days=30)
    contact = _contact(team, "old@example.test", name="Old", phone="+436601234567", consent_at=old)
    row = _changed_person_row(contact, phone="+436601234567")
    first = host_client.post(_edit_url(team), _post(team, [row]))
    assert first.status_code == 400
    body = first.content.decode()
    assert "data-clear-old-confirm" in body and "Yes, clear them and save" in body
    contact.refresh_from_db()
    assert (contact.email, contact.phone, contact.consent_at) == (
        "old@example.test",
        "+436601234567",
        old,
    )
    confirmed = host_client.post(
        _edit_url(team), {**_post(team, [row]), "contacts-0-confirm_clear_old": "on"}
    )
    assert confirmed.status_code == 302
    contact.refresh_from_db()
    assert contact.email == "new@example.test"
    assert (contact.phone, contact.discord_handle) == ("", "")
    assert contact.consent_at is None and contact.consent_by is None


def test_ticking_consent_for_the_new_person_needs_no_confirmation(host_client, team):
    contact = _contact(team, "old@example.test", name="Old", phone="+436601234567")
    row = _changed_person_row(contact, phone="+436609999999", consent="on")
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    contact.refresh_from_db()
    assert contact.phone == "+436609999999" and contact.consent_at is not None


# --- E2: page-level New team, empty leagues, the CSV button --------------------------------


def test_new_team_picker_lists_every_league_and_an_empty_league_has_its_button(
    host_client, tournament
):
    filled = LeagueFactory(tournament=tournament, abbrev="FIL", league_type="soccer")
    empty = LeagueFactory(tournament=tournament, abbrev="EMP", league_type="rescue")
    TeamFactory(league=filled)
    body = host_client.get(
        reverse("tournament:team_list_all", kwargs=_slug(tournament))
    ).content.decode()
    assert "data-new-team-picker" in body
    for league in (filled, empty):
        create = reverse(
            "tournament:team_create", kwargs={**_slug(tournament), "abbrev": league.abbrev}
        )
        assert body.count(f'href="{create}"') >= 1
    # the empty league has its own panel with the button and the import
    assert "No teams in this league yet." in body
    imp = reverse("tournament:team_import", kwargs={**_slug(tournament), "abbrev": "EMP"})
    assert f'href="{imp}"' in body


def test_a_filter_on_the_name_hides_the_empty_leagues(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="EMP", league_type="rescue")
    TeamFactory(league=LeagueFactory(tournament=tournament, abbrev="FIL"), name="Wolves")
    url = reverse("tournament:team_list_all", kwargs=_slug(tournament))
    assert "No teams in this league yet." in host_client.get(url).content.decode()
    assert (
        "No teams in this league yet." not in host_client.get(url, {"q": "Wolves"}).content.decode()
    )


# --- E3: contact kinds ------------------------------------------------------------------------


def test_a_new_tournament_is_seeded_with_member_and_mentor_and_the_seed_is_logged():
    tournament = TournamentFactory()
    assert list(tournament.contact_kinds.values_list("key", "name")) == [
        ("member", "Member"),
        ("mentor", "Mentor"),
    ]
    entries = LogEntry.objects.filter(
        content_type__model="contactkind", action=LogEntry.Action.CREATE
    ).filter(additional_data__tournament_id=tournament.pk)
    assert entries.count() == 2
    assert all(e.additional_data["source"] == "system" for e in entries)


def test_the_kinds_page_adds_renames_and_refuses_a_clash(host_client, tournament):
    url = reverse("tournament:contact_kinds", kwargs=_slug(tournament))
    assert "Member" in host_client.get(url).content.decode()
    assert host_client.post(url, {"new_name": "Coach"}).status_code == 302
    coach = tournament.contact_kinds.get(key="coach")
    assert coach.name == "Coach" and not coach.built_in
    assert host_client.post(url, {"new_name": "coach"}).status_code == 400
    assert host_client.post(url, {f"name_{coach.pk}": "Head coach"}).status_code == 302
    coach.refresh_from_db()
    assert (coach.key, coach.name) == ("coach", "Head coach")
    assert LogEntry.objects.get_for_object(coach).count() == 2  # created, renamed


def test_only_hosts_edit_the_kinds(client_for, tournament):
    url = reverse("tournament:contact_kinds", kwargs=_slug(tournament))
    assert client_for("anon").get(url).status_code in (302, 401, 403, 404)
    assert client_for("host").get(url).status_code == 200


def test_a_contact_can_take_a_new_kind_and_an_unknown_one_is_refused(host_client, team):
    contact_kinds.add_kind(team.league.tournament, "Coach")
    row = {"kind": "coach", "email": "c@example.test"}
    assert host_client.post(_edit_url(team), _post(team, [row])).status_code == 302
    assert team.contacts.get().kind == "coach"
    bad = {"kind": "wizard", "email": "w@example.test"}
    assert host_client.post(_edit_url(team), _post(team, [bad])).status_code == 400


def test_the_audience_tree_follows_the_list(host_client, tournament, team):
    contact_kinds.add_kind(tournament, "Coach")
    team.contacts.create(email="c@example.test", kind="coach")
    directory = aud.Directory(tournament)
    assert directory.contact_kinds == ("member", "mentor", "coach")
    values = aud.from_values(["s:teams:soccer", "c:soccer:coach"], tournament)
    sec = next(s for s in values["sections"] if s["kind"] == "teams")
    assert sec["contacts"] == ["coach"]
    reached = aud.resolve(tournament, {**aud.empty(), "disciplines": ["soccer"]})
    assert ("coach" in reached.contacts) and len(reached.contacts["coach"]) == 1
    # the compose page's tree carries a sub-tick for it
    from core.forms.audience import AudienceTree

    widget = AudienceTree(mode="full")
    widget.directory = directory
    widget.tournament = tournament
    ctx = widget.get_context("who", [], {"id": "id_who"})
    assert "Coach" in {c["label"] for c in ctx["widget"]["contacts"]}


def test_deleting_a_kind_in_use_asks_where_the_contacts_go(host_client, tournament, team):
    coach = contact_kinds.add_kind(tournament, "Coach")
    contact = team.contacts.create(email="c@example.test", kind="coach")
    url = reverse("tournament:contact_kind_delete", kwargs={**_slug(tournament), "pk": coach.pk})
    page = host_client.get(url)
    assert page.status_code == 200 and "1 contact" in page.content.decode()
    assert host_client.post(url).status_code == 400
    assert ContactKind.objects.filter(pk=coach.pk).exists()
    mentor = tournament.contact_kinds.get(key="mentor")
    assert host_client.post(url, {"move_to": mentor.pk}).status_code == 302
    contact.refresh_from_db()
    assert contact.kind == "mentor" and not ContactKind.objects.filter(pk=coach.pk).exists()


def test_member_and_mentor_cannot_be_deleted(host_client, tournament):
    mentor = tournament.contact_kinds.get(key="mentor")
    url = reverse("tournament:contact_kind_delete", kwargs={**_slug(tournament), "pk": mentor.pk})
    assert host_client.get(url).status_code == 404


def test_csv_contact_kind_accepts_the_added_kind(tournament, league):
    import io

    from core.csv_import import parse_teams_csv

    contact_kinds.add_kind(tournament, "Coach")
    text = "name,contact_kind,contact_name,contact_email\nWolves,coach,Pat,pat@example.test\n"
    parsed = parse_teams_csv(io.BytesIO(text.encode()), league)
    assert not parsed.rows[0].errors
    bad = text.replace("coach", "wizard")
    assert parse_teams_csv(io.BytesIO(bad.encode()), league).rows[0].errors


# --- E2 migration: a team with a profile keeps its link --------------------------------------


@pytest.mark.django_db(transaction=True)
def test_the_profile_token_moves_to_the_team_on_migrating():
    def migrate(targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        leaves = [n for n in executor.loader.graph.leaf_nodes() if n[0] != "rescue"]
        executor.migrate([*targets, *leaves])
        return executor.loader.project_state([*targets, *leaves]).apps

    apps = migrate([("rescue", "0015_documentconfig_scope")])
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Team = apps.get_model("core", "Team")
    Profile = apps.get_model("rescue", "RescueTeamProfile")
    # at 0015 the profile still has its token column
    t = Tournament.objects.create(
        name="T", slug="t-tok", start_date="2026-01-01", end_date="2026-01-02"
    )
    lg = League.objects.create(tournament=t, name="L", abbrev="LL", league_type="rescue", order=0)
    with_profile = Team.objects.create(league=lg, name="A")
    without = Team.objects.create(league=lg, name="B")
    Profile.objects.create(team=with_profile, access_token="kept-token-" + "x" * 20)
    try:
        apps = migrate([("rescue", "0016_remove_rescueteamprofile_access_token")])
        Team = apps.get_model("core", "Team")
        assert Team.objects.get(pk=with_profile.pk).portal_token == "kept-token-" + "x" * 20
        assert len(Team.objects.get(pk=without.pk).portal_token) >= 40
        entries = apps.get_model("auditlog", "LogEntry").objects.filter(
            additional_data__migration="rescue.0016_remove_rescueteamprofile_access_token",
            additional_data__tournament_id=t.pk,
        )
        assert entries.count() == 1
        entry = entries.get()
        assert entry.changes == {"team_portal_tokens": ["[redacted]", "[redacted]"]}
        assert "kept-token-" not in str(entry.changes) + str(entry.additional_data)
    finally:
        migrate([("rescue", "0016_remove_rescueteamprofile_access_token")])
