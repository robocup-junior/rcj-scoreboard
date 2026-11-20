"""Default roles for people added to a tournament (#413)."""

import io
import re

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.audit import audit_context
from core.csv_import_volunteer import COLUMN_ORDER
from core.default_roles import (
    SELF_ADDED,
    default_keys_given_by,
    default_roles_for,
    grant_default_roles,
    roles_for_keys,
)
from core.forms.volunteer import VolunteerForm
from core.models import Person, Role, RoleAssignment, Tournament, TournamentMembership
from core.roles import ROLES
from core.tests.factories import UserFactory
from core.tests.volunteer_import_helpers import post_confirm
from soccer.referee_link import link_referees
from soccer.tests.factories import RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission, permission_assignments

pytestmark = pytest.mark.django_db

ALL = set(ROLES)
NON_COMMITTEE = {key for key, role in ROLES.items() if not role.committee}
SOCCER_PEER = {"soccer.scorekeeper", "soccer.inspector", "soccer.reviewer"}


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _narrow(tournament, keys):
    tournament.default_roles.set(roles_for_keys(tournament, keys))


def _default_keys(tournament):
    return {role.permission for role in tournament.default_roles.all()}


def _held(tournament, email):
    return set(
        permission_assignments(tournament)
        .filter(person__user__email=email)
        .values_list("role__permission", flat=True)
    )


@pytest.fixture
def soccer_chair(tournament):
    user = UserFactory()
    give_permission(user, tournament, "soccer.committee")
    return user


def test_a_tournament_made_by_create_has_its_builtin_roles_and_default_list():
    tournament = Tournament.objects.create(
        name="Bare", slug="bare", region="germany", start_date="2026-01-01", end_date="2026-01-02"
    )
    assert sorted(tournament.roles.exclude(permission="").values_list("permission", flat=True)) == (
        sorted(ROLES)
    )
    assert tournament.roles.filter(is_referee=True, name="Referee").count() == 1
    assert {role.permission for role in tournament.default_roles.all()} == ALL
    tournament.save()  # only a new row gets them
    assert tournament.roles.count() == len(ROLES) + 1


def test_a_new_tournament_defaults_to_every_permission_role_and_never_host(tournament):
    roles = default_roles_for(tournament, self_added=False)
    assert [role.permission for role in roles] == list(ROLES)
    assert not any(role.is_referee for role in roles)
    assert tournament.default_roles_for_self_added is True


def test_host_gets_every_role_pre_ticked(tournament, host):
    assert set(default_keys_given_by(tournament, host)) == ALL


def test_narrowed_set_is_what_gets_pre_ticked(tournament, host):
    _narrow(tournament, ["soccer.scorekeeper"])
    assert default_keys_given_by(tournament, host) == ["soccer.scorekeeper"]


def test_committee_scoping_leaves_out_committee_and_the_other_sport(tournament, soccer_chair):
    assert set(default_keys_given_by(tournament, soccer_chair)) == SOCCER_PEER
    assert not any(
        key.startswith("rescue.") for key in default_keys_given_by(tournament, soccer_chair)
    )


def test_no_actor_gets_the_whole_default_set_committee_included(tournament):
    assert set(default_keys_given_by(tournament, None)) == ALL
    assert any(ROLES[k].committee for k in default_keys_given_by(tournament, None))


def test_a_default_role_without_a_permission_set_is_given_only_by_an_organizer(
    tournament, host, soccer_chair
):
    desk = Role.objects.create(tournament=tournament, name="Desk")
    tournament.default_roles.add(desk)
    assert desk in default_roles_for(tournament, self_added=False)
    assert "" not in default_keys_given_by(tournament, host)  # a tick list posts keys only
    user = UserFactory(email="new@example.test")
    newly = grant_default_roles(None, tournament, user, actor=soccer_chair)
    assert desk not in newly
    newly = grant_default_roles(None, tournament, user, actor=host)
    assert desk in newly
    assert RoleAssignment.objects.filter(person__user=user, role=desk).exists()


def test_self_added_follows_the_setting(tournament, host):
    assert default_keys_given_by(tournament, host, added_by=SELF_ADDED)
    tournament.default_roles_for_self_added = False
    tournament.save()
    assert default_keys_given_by(tournament, host, added_by=SELF_ADDED) == []
    assert default_keys_given_by(tournament, host)  # host-added is unaffected


def test_grant_default_roles_grants_audits_and_mails_once(tournament, rf):
    person = UserFactory(email="new@example.test")
    request = rf.get("/")
    request.user = person
    newly = grant_default_roles(request, tournament, person, actor=None)
    assert {role.permission for role in newly} == ALL
    assert _held(tournament, "new@example.test") == {role.permission for role in newly}
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["new@example.test"]
    for role in newly:
        assert ROLES[role.permission].label in mail.outbox[0].body
    assert LogEntry.objects.filter(
        content_type__model="roleassignment",
        object_pk__in=[str(g.pk) for g in permission_assignments(tournament, person)],
    ).count() == len(newly)
    # A second run grants nothing and sends nothing.
    assert grant_default_roles(request, tournament, person, actor=None) == []
    assert len(mail.outbox) == 1


def test_grant_default_roles_skips_an_inactive_account(tournament, rf):
    person = UserFactory(is_active=False)
    assert grant_default_roles(rf.get("/"), tournament, person) == []
    assert not RoleAssignment.objects.filter(person__user=person).exists()


# -- volunteer manager ----------------------------------------------------------


def test_new_volunteer_form_pre_ticks_defaults_and_the_login_account(tournament, host):
    form = VolunteerForm(tournament=tournament, actor=host)
    assert set(form.fields["assigned_roles"].initial) == ALL
    assert form.fields["link_account"].initial is True


def test_new_volunteer_form_pre_ticks_only_the_narrowed_set(tournament, host):
    _narrow(tournament, ["rescue.judge"])
    form = VolunteerForm(tournament=tournament, actor=host)
    assert form.fields["assigned_roles"].initial == ["rescue.judge"]


def test_editing_a_volunteer_does_not_pre_tick(tournament, host):
    volunteer = Person.objects.create(
        tournament=tournament, first_name="A", last_name="B", email="a@example.test"
    )
    form = VolunteerForm(tournament=tournament, actor=host, instance=volunteer)
    assert not form.fields["assigned_roles"].initial


def test_create_view_renders_the_default_roles_ticked(host_client, tournament):
    html = host_client.get(_url("volunteer_create", tournament)).content.decode()
    assert html.count('name="assigned_roles"') >= len(ROLES)
    ticked = [
        line for line in html.splitlines() if 'name="assigned_roles"' in line and "checked" in line
    ]
    assert len(ticked) == len(ROLES)


def test_untick_on_create_is_honoured_and_one_mail_lists_all_roles(host_client, tournament):
    keep = sorted(ALL - {"soccer.inspector"})
    response = host_client.post(
        _url("volunteer_create", tournament),
        {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.org",
            "gender": "female",
            "age": "31",
            "country": "GB",
            "english_proficiency": "native",
            "notes": "",
            "preferences": "",
            "league_type": "",
            "link_account": "on",
            "assigned_roles": keep,
        },
    )
    assert response.status_code == 302
    assert _held(tournament, "ada@example.org") == set(keep)
    assert len(mail.outbox) == 1
    assert "Soccer committee" in mail.outbox[0].body


# -- CSV import -----------------------------------------------------------------


def _upload(*rows):
    lines = [",".join(COLUMN_ORDER)]
    for row in rows:
        lines.append(",".join(f'"{row.get(c, "")}"' for c in COLUMN_ORDER))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode())
    upload.name = "volunteers.csv"
    return upload


def _import(client, tournament, rows, **confirm):
    preview = client.post(_url("volunteer_import", tournament), {"csv_file": _upload(*rows)})
    # Default roles are staff grants, so the preview asks the host to tick the staff box.
    post_confirm(client, tournament, {"confirm_staff": "on", **confirm})
    return preview


ROWS = [
    {"first_name": "Judy", "last_name": "J", "email": "judy@example.test"},
    {"first_name": "Nomail", "last_name": "N"},
]


def test_import_preview_pre_ticks_the_defaults(host_client, tournament):
    preview = _import(host_client, tournament, ROWS)
    html = preview.content.decode()
    assert html.count('name="default_roles"') == len(ROLES)
    for key in ROLES:
        assert f'value="{key}" checked' in html, key


def test_import_preview_lists_who_gets_an_account_and_a_roles_email(host_client, tournament):
    UserFactory(email="known@example.test")
    rows = [
        *ROWS,
        {"first_name": "Kay", "last_name": "K", "email": "known@example.test"},
    ]
    html = _import(host_client, tournament, rows).content.decode()
    assert "Judy J &lt;judy@example.test&gt;" in html
    assert "new account" in html
    assert "Kay K &lt;known@example.test&gt;" in html
    assert "has an account" in html
    assert "Nomail" in html  # in the table of rows ...
    assert "Nomail N &lt;" not in html  # ... but not in the list of people to be emailed
    assert "2 new volunteers with an email" in html


def test_import_grants_defaults_to_new_volunteers_with_an_email_only(host_client, tournament):
    _import(host_client, tournament, ROWS)
    assert _held(tournament, "judy@example.test") == ALL
    assert Person.objects.get(first_name="Nomail").user_id is None
    assert len(mail.outbox) == 1


def test_import_preview_counts_the_default_roles_as_staff_grants(host_client, tournament):
    preview = _import(host_client, tournament, ROWS)
    summary = preview.context["summary"]
    assert summary["staff_grants"] == len(ROLES) and summary["new_accounts"] == 1
    assert 'name="confirm_staff"' in preview.content.decode()


def test_import_confirm_without_the_staff_tick_grants_no_default_roles(host_client, tournament):
    host_client.post(_url("volunteer_import", tournament), {"csv_file": _upload(*ROWS)})
    post_confirm(host_client, tournament)
    assert not Person.objects.exists()
    assert not permission_assignments(tournament).exists()


def test_import_honours_unticked_default_roles(host_client, tournament):
    _import(
        host_client,
        tournament,
        ROWS,
        default_roles_shown="1",
        default_roles=["rescue.judge", "soccer.scorekeeper"],
    )
    assert _held(tournament, "judy@example.test") == {"rescue.judge", "soccer.scorekeeper"}
    assert len(mail.outbox) == 1


def test_import_with_everything_unticked_grants_nothing(host_client, tournament):
    _import(host_client, tournament, ROWS, default_roles_shown="1")
    assert _held(tournament, "judy@example.test") == set()
    assert mail.outbox == []


@pytest.mark.parametrize("confirm_staff", [True, False])
@pytest.mark.parametrize("selected", [[], ["rescue.judge"]])
def test_import_keeps_default_role_choices_alongside_a_file_role(
    host_client, tournament, confirm_staff, selected
):
    preview = host_client.post(
        _url("volunteer_import", tournament),
        {"csv_file": _upload({**ROWS[0], "assigned_roles": "Scorekeeper"})},
    )
    assert 'name="default_roles_shown"' in preview.content.decode()
    payload = {"default_roles_shown": "1", "default_roles": selected}
    if confirm_staff:
        payload["confirm_staff"] = "on"
    response = post_confirm(host_client, tournament, payload)
    if not confirm_staff:
        assert response.status_code == 400
        assert not Person.objects.exists()
        assert mail.outbox == []
        # Submit the retry page's role controls as a browser would.
        payload = {"confirm_staff": "on", "default_roles": []}
        for tag in re.findall(r"<input\b[^>]*>", response.content.decode()):
            if 'name="default_roles_shown"' in tag:
                payload["default_roles_shown"] = "1"
            elif 'name="default_roles"' in tag and (
                'type="hidden"' in tag or re.search(r"\bchecked\b", tag)
            ):
                payload["default_roles"].append(re.search(r'value="([^"]*)"', tag)[1])
        assert payload["default_roles_shown"] == "1"
        assert payload["default_roles"] == selected
        response = post_confirm(host_client, tournament, payload)
    assert response.status_code == 302
    expected = {"soccer.scorekeeper", *selected}
    assert _held(tournament, "judy@example.test") == expected
    assert len(mail.outbox) == 1
    for key, role in ROLES.items():
        assert (role.label in mail.outbox[0].body) == (key in expected)


# -- Users & roles ---------------------------------------------------------------


def test_staff_panel_pre_ticks_the_defaults_but_not_host(host_client, tournament):
    html = host_client.get(_url("staff_roles", tournament)).content.decode()
    boxes = [line for line in html.splitlines() if 'name="roles"' in line]
    assert len(boxes) == len(ROLES) + 1  # every role and the host option
    ticked = [line for line in boxes if "checked" in line]
    assert len(ticked) == len(ROLES)
    assert not any('value="host"' in line for line in ticked)


def test_committee_staff_panel_only_offers_and_ticks_roles_it_can_grant(
    client, tournament, soccer_chair
):
    client.force_login(soccer_chair)
    html = client.get(_url("staff_roles", tournament)).content.decode()
    # The invite row (its boxes belong to the invite form); the people rows above are other forms.
    boxes = [
        line
        for line in html.splitlines()
        if 'form="invite-form"' in line and 'name="roles"' in line
    ]
    assert len(boxes) == len(SOCCER_PEER)
    assert all("checked" in line for line in boxes)  # the invite row: only what it may give


def test_granting_the_ticked_roles_makes_one_mail_and_never_a_host(host_client, tournament):
    response = host_client.post(
        _url("staff_roles", tournament),
        {"action": "grant", "email": "p@example.test", "roles": sorted(ALL)},
    )
    assert response.status_code == 302
    assert _held(tournament, "p@example.test") == ALL
    assert not TournamentMembership.objects.filter(user__email="p@example.test").exists()
    assert len(mail.outbox) == 1


def test_a_committee_member_cannot_post_a_role_it_may_not_grant(client, tournament, soccer_chair):
    client.force_login(soccer_chair)
    response = client.post(
        _url("staff_roles", tournament),
        {"action": "grant", "email": "p@example.test", "roles": ["rescue.judge"]},
    )
    assert response.status_code == 403
    assert not RoleAssignment.objects.filter(person__user__email="p@example.test").exists()


# -- referee login link ---------------------------------------------------------


def test_referee_login_grants_only_roles_the_creator_may_grant(client, tournament, soccer_chair):
    client.force_login(soccer_chair)
    response = _referee_post(client, tournament, email="ref@example.test")
    assert response.status_code == 302
    referee = tournament.referees.get()
    assert referee.user_id is None
    assert not RoleAssignment.objects.filter(person__user__email="ref@example.test").exists()

    user = UserFactory(email="ref@example.test")
    assert link_referees(user) == 1
    referee.refresh_from_db()
    assert referee.user_id == user.pk
    assert _held(tournament, user.email) == SOCCER_PEER


@pytest.mark.parametrize("missing_entry", [False, True])
def test_referee_login_without_a_known_creator_links_without_grants(tournament, missing_entry):
    referee = RefereeFactory(tournament=tournament, login_email="ref@example.test")
    if missing_entry:
        LogEntry.objects.get_for_object(referee).delete()
    user = UserFactory(email="ref@example.test")
    assert link_referees(user) == 1
    referee.refresh_from_db()
    assert referee.user_id == user.pk
    assert not permission_assignments(tournament, user).exists()


def test_linking_a_referee_login_grants_the_default_set_without_committee_roles(
    tournament, client, host
):
    with audit_context(actor=host):
        RefereeFactory(tournament=tournament, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    request = client.get("/").wsgi_request
    request.user = user
    assert link_referees(user, request) == 1
    assert _held(tournament, "ref@example.test") == NON_COMMITTEE  # no implicit committee grants
    assert not TournamentMembership.objects.filter(user=user).exists()
    assert len(mail.outbox) == 1
    assert "You were made" in mail.outbox[0].body  # not "ref@example.test made you"


def test_login_time_grants_carry_an_audit_reason(tournament, client, host):
    with audit_context(actor=host):
        RefereeFactory(tournament=tournament, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    request = client.get("/").wsgi_request
    request.user = user
    link_referees(user, request)
    grants = permission_assignments(tournament, user)
    assert grants.count() == len(NON_COMMITTEE)
    entries = LogEntry.objects.get_for_objects(grants)
    assert entries.count() == len(NON_COMMITTEE)
    assert {e.additional_data["reason"] for e in entries} == {"referee sign-in link"}


def test_referee_form_grant_is_inside_the_save(host_client, tournament, monkeypatch):
    UserFactory(email="ref@example.test")

    def boom(*args, **kwargs):
        raise RuntimeError("grant failed")

    monkeypatch.setattr("core.views.referee.grant_default_roles", boom)
    with pytest.raises(RuntimeError):
        _referee_post(host_client, tournament, email="ref@example.test")
    # The link rolled back with the failed grant: nothing half-saved.
    assert not tournament.referees.filter(first_name="Ada").exists()


def test_linking_a_referee_login_honours_a_narrowed_set(tournament, host):
    _narrow(tournament, ["soccer.inspector"])
    with audit_context(actor=host):
        RefereeFactory(tournament=tournament, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    link_referees(user)
    assert _held(tournament, "ref@example.test") == {"soccer.inspector"}


def test_the_self_added_setting_does_not_gate_a_host_typed_referee(tournament, host):
    tournament.default_roles_for_self_added = False
    tournament.save()
    with audit_context(actor=host):
        RefereeFactory(tournament=tournament, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    link_referees(user)
    assert _held(tournament, "ref@example.test")


def test_linking_in_an_archived_tournament_grants_nothing():
    from core.tests.factories import TournamentFactory

    archived = TournamentFactory(is_archived=True)
    with audit_context(actor=UserFactory(is_superuser=True)):
        RefereeFactory(tournament=archived, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    assert link_referees(user) == 1
    assert not RoleAssignment.objects.filter(person__user=user).exists()


def test_legacy_login_defaults_do_not_grant_committee_roles_even_when_they_are_defaults(
    tournament, host
):
    assert _default_keys(tournament) == ALL
    with audit_context(actor=host):
        RefereeFactory(tournament=tournament, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    link_referees(user)
    held = _held(tournament, "ref@example.test")
    assert not {"soccer.committee", "rescue.committee"} & held
    assert held == NON_COMMITTEE


def test_a_role_excluded_from_the_defaults_is_not_granted_at_login(tournament, host):
    _narrow(tournament, sorted(ALL - {"soccer.inspector"}))
    with audit_context(actor=host):
        RefereeFactory(tournament=tournament, login_email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    link_referees(user)
    assert _held(tournament, "ref@example.test") == NON_COMMITTEE - {"soccer.inspector"}


# -- referee form with an existing account ---------------------------------------


def _referee_post(client, tournament, **extra):
    data = {"first_name": "Ada", "last_name": "Lovelace", "active": "on", **extra}
    return client.post(_url("referee_create", tournament), data)


def test_referee_form_without_posted_ticks_grants_only_non_committee_defaults(
    host_client, tournament
):
    person = UserFactory(email="ref@example.test")
    html = host_client.get(_url("referee_create", tournament)).content.decode()
    assert all(f'value="{key}"' in html for key in ROLES)  # PR532 now offers explicit ticks
    response = _referee_post(host_client, tournament, email="ref@example.test")
    assert response.status_code == 302
    assert tournament.referees.get().user_id == person.pk
    assert _held(tournament, "ref@example.test") == NON_COMMITTEE
    assert not TournamentMembership.objects.filter(user=person).exists()
    assert len(mail.outbox) == 1
    assert RoleAssignment.objects.filter(person__user=person).first().granted_by.is_active


def test_referee_form_by_a_committee_member_grants_only_what_it_may(
    client, tournament, soccer_chair
):
    UserFactory(email="ref@example.test")
    client.force_login(soccer_chair)
    response = _referee_post(client, tournament, email="ref@example.test")
    assert response.status_code == 302
    assert _held(tournament, "ref@example.test") == SOCCER_PEER


def test_a_login_link_typed_by_a_committee_member_grants_no_committee_role(
    client, tournament, soccer_chair
):
    client.force_login(soccer_chair)
    assert _referee_post(client, tournament, email="later@example.test").status_code == 302
    user = UserFactory(email="later@example.test")
    assert link_referees(user) == 1
    held = _held(tournament, "later@example.test")
    assert held == SOCCER_PEER
    assert not {"soccer.committee", "rescue.committee"} & held


def test_referee_form_with_an_unknown_email_grants_nothing_yet(host_client, tournament):
    _referee_post(host_client, tournament, email="new@example.test")
    assert not _held(tournament, "new@example.test")
    assert len(mail.outbox) == 0


def test_resaving_a_linked_referee_does_not_regrant(host_client, tournament):
    UserFactory(email="ref@example.test")
    _referee_post(host_client, tournament, email="ref@example.test")
    permission_assignments(tournament).filter(person__user__email="ref@example.test").delete()
    referee = tournament.referees.get()
    host_client.post(
        _url("referee_edit", tournament, pk=referee.pk),
        {"first_name": "Ada", "last_name": "L", "active": "on", "email": "ref@example.test"},
    )
    assert _held(tournament, "ref@example.test") == set()


# -- settings form --------------------------------------------------------------


def _settings_post(tournament, **overrides):
    data = {
        "name": tournament.name,
        "slug": tournament.slug,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "description": "",
        **overrides,
    }
    return {k: v for k, v in data.items() if v is not None}


def test_settings_form_stores_the_ticked_roles_as_the_default_list(host_client, tournament):
    host_client.post(
        _url("edit", tournament),
        _settings_post(tournament, default_roles=sorted(ALL - {"rescue.judge"})),
    )
    assert _default_keys(tournament) == ALL - {"rescue.judge"}


def test_settings_form_keeps_a_default_role_it_does_not_show(host_client, tournament):
    desk = Role.objects.create(tournament=tournament, name="Desk")
    tournament.default_roles.add(desk)
    host_client.post(
        _url("edit", tournament), _settings_post(tournament, default_roles=["rescue.judge"])
    )
    assert set(tournament.default_roles.all()) == {
        desk,
        Role.objects.get(tournament=tournament, permission="rescue.judge"),
    }


def test_settings_form_saves_the_narrowed_set_and_the_switch(host_client, tournament):
    response = host_client.post(
        _url("edit", tournament),
        _settings_post(tournament, default_roles=["rescue.judge", "soccer.scorekeeper"]),
    )
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert _default_keys(tournament) == {"rescue.judge", "soccer.scorekeeper"}
    assert tournament.default_roles_for_self_added is False  # unticked box posts nothing


def test_settings_form_shows_current_values(host_client, tournament):
    _narrow(tournament, ["rescue.judge"])
    html = host_client.get(_url("edit", tournament)).content.decode()
    boxes = [line for line in html.splitlines() if 'name="default_roles"' in line]
    assert len(boxes) == len(ROLES)
    assert [b for b in boxes if "checked" in b] and len([b for b in boxes if "checked" in b]) == 1
    assert 'name="default_roles_for_self_added"' in html


def test_a_non_host_cannot_change_the_defaults(client, tournament, soccer_chair):
    client.force_login(soccer_chair)
    response = client.post(_url("edit", tournament), _settings_post(tournament, default_roles=[]))
    assert response.status_code == 403
    assert _default_keys(tournament) == ALL


def test_settings_are_locked_when_archived(host_client, tournament):
    with unlogged_writes("test data: the tournament is archived before the settings post"):
        Tournament.objects.filter(pk=tournament.pk).update(
            is_archived=True, archived_at=timezone.now()
        )
    tournament.refresh_from_db()
    response = host_client.post(
        _url("edit", tournament), _settings_post(tournament, default_roles=[])
    )
    assert response.status_code == 423
    assert _default_keys(tournament) == ALL


def test_changing_the_defaults_is_audit_logged(host_client, tournament):
    host_client.post(
        _url("edit", tournament), _settings_post(tournament, default_roles=["rescue.judge"])
    )
    entries = LogEntry.objects.filter(
        content_type__model="tournament", object_pk=str(tournament.pk)
    )
    assert any("default_roles" in entry.changes for entry in entries)


def test_settings_form_groups_the_default_roles_by_sport_and_says_who_they_apply_to(
    host_client, tournament
):
    html = host_client.get(_url("edit", tournament)).content.decode()
    assert "Applies to every person added to this tournament" in html
    group = html[html.index('id="id_default_roles"') :]
    # VA-05: Rescue, OnStage, Soccer, omitting disciplines with no grantable roles.
    assert group.index(">Rescue<") < group.index("Rescue committee") < group.index(">Soccer<")
    assert group.index(">Soccer<") < group.index("Soccer committee")
    assert "(Soccer)" not in html


def test_settings_form_explains_the_daily_hours_apply_to_every_day(host_client, tournament):
    html = host_client.get(_url("edit", tournament)).content.decode()
    assert "Avoid calendar item to the calendar" in html
    assert "Show volunteer application on tournament page" not in html
    accounts = host_client.get(_url("staff_roles", tournament)).content.decode()
    assert "Show volunteer application on tournament page" in accounts
