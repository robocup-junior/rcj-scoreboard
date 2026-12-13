"""Default roles for people added to a tournament (#413)."""

import io
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.forms.volunteer import VolunteerForm
from core.models import Person, Role, RoleAssignment, Tournament, TournamentMembership
from core.people.builtin_roles import ensure_builtin_roles
from core.people.csv_import import COLUMN_ORDER
from core.people.default_roles import (
    SELF_ADDED,
    default_keys_given_by,
    default_roles_for,
    default_roles_given_by,
    grant_default_roles,
    roles_for_keys,
    start_role_list,
)
from core.people.service import link_people, permission_role, person_for
from core.roles import ROLES
from core.tests.factories import PersonFactory, UserFactory
from core.tests.volunteer_import_helpers import post_confirm
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission, permission_assignments

pytestmark = pytest.mark.django_db

ALL = set(ROLES)
DEFAULTS = {key for key, role in ROLES.items() if not role.committee}
# What a soccer committee may give, and what it gives by default (never the referee role).
SOCCER_PEER = {"soccer.inspector", "soccer.reviewer", "soccer.interviewer"}
SOCCER_DEFAULTS = SOCCER_PEER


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
    referee = tournament.roles.get(is_referee=True)
    assert (referee.name, referee.permission, referee.league_id) == ("Soccer: Referee", "", None)
    assert {role.permission for role in tournament.default_roles.all()} == DEFAULTS
    tournament.save()  # only a new row gets them
    assert tournament.roles.count() == len(ROLES) + 1


def test_creating_a_tournament_logs_one_create_entry_per_builtin_role():
    tournament = Tournament.objects.create(
        name="Logged",
        slug="logged",
        region="germany",
        start_date="2026-01-01",
        end_date="2026-01-02",
    )
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Role),
        action=LogEntry.Action.CREATE,
        additional_data__tournament_id=tournament.pk,
    )
    assert sorted(entries.values_list("object_pk", flat=True)) == sorted(
        str(pk) for pk in tournament.roles.values_list("pk", flat=True)
    )
    assert entries.count() == len(ROLES) + 1
    # No request here, so the system wrote them.
    assert {e.additional_data["source"] for e in entries} == {
        "system"
    }  # a seed, like the categories


def test_a_tournament_created_in_a_request_logs_its_roles_to_the_creator(
    region_admin_client, region_admin, tournament
):
    """Same trail as saving each role in the request: the creator is the actor, the source ``web``."""
    region_admin_client.post(
        reverse("core:tournament_create"),
        {
            "name": "Made",
            "slug": "made",
            "region": tournament.region,
            "start_date": "2026-06-01",
            "end_date": "2026-06-03",
            "timezone": "Europe/Bratislava",
        },
    )
    tournament = Tournament.objects.get(slug="made")
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Role),
        action=LogEntry.Action.CREATE,
        additional_data__tournament_id=tournament.pk,
    )
    assert entries.count() == len(ROLES) + 1
    assert {(e.actor_id, e.actor_email, e.additional_data["source"]) for e in entries} == {
        (region_admin.pk, region_admin.email, "web")
    }


def test_ensure_builtin_roles_creates_only_what_is_missing(tournament):
    kept = permission_role(tournament, "soccer.inspector")
    tournament.roles.exclude(pk=kept.pk).delete()

    roles = ensure_builtin_roles(tournament)

    assert set(roles) == {*ROLES, "Soccer: Referee"}
    assert roles["soccer.inspector"] == kept
    assert tournament.roles.count() == len(ROLES) + 1


def test_ensure_builtin_roles_reports_a_name_taken_by_a_plain_role(tournament):
    tournament.roles.filter(permission="soccer.inspector").delete()
    Role.objects.create(tournament=tournament, name=ROLES["soccer.inspector"].display_label)

    with pytest.raises(ValidationError, match="already exists"):
        ensure_builtin_roles(tournament)


def test_a_new_tournament_defaults_to_every_role_but_committees_and_referee(tournament):
    roles = default_roles_for(tournament, self_added=False)
    assert [role.permission for role in roles] == [k for k in ROLES if k in DEFAULTS]
    assert not any(role.is_referee for role in roles)
    assert tournament.default_roles_for_self_added is True


def test_committee_scoping_leaves_out_committee_and_the_other_sport(tournament, soccer_chair):
    assert set(default_keys_given_by(tournament, soccer_chair)) == SOCCER_DEFAULTS
    assert not any(
        key.startswith("rescue.") for key in default_keys_given_by(tournament, soccer_chair)
    )


def test_a_committee_or_referee_role_left_in_an_older_default_list_is_never_a_default(
    tournament, host
):
    tournament.default_roles.add(*(permission_role(tournament, k) for k in ALL - DEFAULTS))
    assert set(default_keys_given_by(tournament, None)) == DEFAULTS
    assert set(default_keys_given_by(tournament, host)) == DEFAULTS


def test_a_default_role_without_a_permission_set_is_given_only_by_an_organizer(
    tournament, host, soccer_chair
):
    desk = Role.objects.create(tournament=tournament, name="Desk")
    tournament.default_roles.add(desk)
    assert desk in default_roles_for(tournament, self_added=False)
    assert "" not in default_keys_given_by(tournament, host)  # a tick list posts keys only
    user = UserFactory(email="new@example.test")
    holder = person_for(user, tournament)
    newly = grant_default_roles(None, holder, actor=soccer_chair)
    assert desk not in newly
    newly = grant_default_roles(None, holder, actor=host)
    assert desk in newly
    assert RoleAssignment.objects.filter(person__user=user, role=desk).exists()


def test_self_added_follows_the_setting(tournament, host):
    assert default_keys_given_by(tournament, host, added_by=SELF_ADDED)
    tournament.default_roles_for_self_added = False
    tournament.save()
    assert default_keys_given_by(tournament, host, added_by=SELF_ADDED) == []
    assert default_keys_given_by(tournament, host)  # host-added is unaffected


def test_grant_default_roles_skips_an_inactive_account(tournament, rf):
    person = UserFactory(is_active=False)
    holder = PersonFactory(tournament=tournament, user=person)
    assert grant_default_roles(rf.get("/"), holder) == []
    assert not RoleAssignment.objects.filter(person__user=person).exists()


# -- volunteer manager ----------------------------------------------------------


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
    html = host_client.get(_url("person_create", tournament)).content.decode()
    assert html.count('name="assigned_roles"') >= len(ROLES)
    ticked = [
        line for line in html.splitlines() if 'name="assigned_roles"' in line and "checked" in line
    ]
    assert len(ticked) == len(DEFAULTS)


def test_untick_on_create_is_honoured_and_one_mail_lists_all_roles(host_client, tournament):
    keep = sorted(ALL - {"soccer.inspector"})
    response = host_client.post(
        _url("person_create", tournament),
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
    assert "Soccer: League organizer" in mail.outbox[0].body


# -- CSV import -----------------------------------------------------------------


def _upload(*rows):
    lines = [",".join(COLUMN_ORDER)]
    for row in rows:
        lines.append(",".join(f'"{row.get(c, "")}"' for c in COLUMN_ORDER))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode())
    upload.name = "volunteers.csv"
    return upload


def _import(client, tournament, rows, **confirm):
    preview = client.post(_url("people_import", tournament), {"csv_file": _upload(*rows)})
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
    assert html.count('name="default_roles"') == len(DEFAULTS)  # never a committee role
    for key in DEFAULTS:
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
    assert _held(tournament, "judy@example.test") == DEFAULTS
    assert Person.objects.get(first_name="Nomail").user_id is None
    assert len(mail.outbox) == 1


def test_import_preview_counts_the_default_roles_as_staff_grants(host_client, tournament):
    preview = _import(host_client, tournament, ROWS)
    summary = preview.context["summary"]
    assert summary["staff_grants"] == len(DEFAULTS) and summary["new_accounts"] == 1
    assert 'name="confirm_staff"' in preview.content.decode()


def test_import_confirm_without_the_staff_tick_grants_no_default_roles(host_client, tournament):
    host_client.post(_url("people_import", tournament), {"csv_file": _upload(*ROWS)})
    post_confirm(host_client, tournament)
    assert not Person.objects.exists()
    assert not permission_assignments(tournament).exists()


def test_import_honours_unticked_default_roles(host_client, tournament):
    _import(
        host_client,
        tournament,
        ROWS,
        default_roles_shown="1",
        default_roles=["rescue.judge", "soccer.inspector"],
    )
    assert _held(tournament, "judy@example.test") == {"rescue.judge", "soccer.inspector"}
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
        _url("people_import", tournament),
        {"csv_file": _upload({**ROWS[0], "assigned_roles": "Robot inspector"})},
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
    expected = {"soccer.inspector", *selected}
    assert _held(tournament, "judy@example.test") == expected
    assert len(mail.outbox) == 1
    for key, role in ROLES.items():
        assert (role.display_label in mail.outbox[0].body) == (key in expected)


# -- Add person (Everyone) -----------------------------------------------------------


def _offered(form) -> set[str]:
    """The permission keys the Add person form's role list offers."""
    choices = form.fields["assigned_roles"].choices
    return {value for _group, options in choices for value, _ in options if value in ROLES}


def test_add_person_pre_ticks_the_defaults_and_never_offers_host(host_client, tournament):
    form = host_client.get(_url("person_create", tournament)).context["form"]
    assert _offered(form) == ALL
    assert set(form.fields["assigned_roles"].initial) == DEFAULTS
    assert form.fields["link_account"].initial is True


def test_committee_add_person_only_offers_and_ticks_roles_it_can_grant(
    client, tournament, soccer_chair
):
    client.force_login(soccer_chair)
    form = client.get(_url("person_create", tournament)).context["form"]
    assert _offered(form) == SOCCER_PEER
    assert set(form.fields["assigned_roles"].initial) == SOCCER_DEFAULTS


def test_adding_with_the_ticked_roles_makes_one_mail_and_never_a_host(host_client, tournament):
    response = host_client.post(
        _url("person_create", tournament),
        {
            "first_name": "P",
            "last_name": "Q",
            "email": "p@example.test",
            "assigned_roles": sorted(ALL),
            "link_account": "on",
        },
    )
    assert response.status_code == 302
    assert _held(tournament, "p@example.test") == ALL
    assert not TournamentMembership.objects.filter(user__email="p@example.test").exists()
    assert len(mail.outbox) == 1


def test_a_committee_member_cannot_post_a_role_it_may_not_grant(client, tournament, soccer_chair):
    client.force_login(soccer_chair)
    response = client.post(
        _url("person_create", tournament),
        {
            "first_name": "P",
            "last_name": "Q",
            "email": "p@example.test",
            "assigned_roles": ["rescue.judge"],
            "link_account": "on",
        },
    )
    assert response.status_code == 400
    assert not RoleAssignment.objects.filter(person__user__email="p@example.test").exists()


# -- a referee: the roles hang on the person ------------------------------------


def test_a_factory_referee_gets_no_roles_at_sign_in(tournament):
    """Roles come from a role assignment on the person, never from the sign-in itself."""
    referee = RefereeFactory(tournament=tournament, person__email="ref@example.test")
    user = UserFactory(email="ref@example.test")
    assert link_people(user) == [referee.person]
    assert not permission_assignments(tournament, user).exists()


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
        _settings_post(tournament, default_roles=["rescue.judge", "soccer.inspector"]),
    )
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert _default_keys(tournament) == {"rescue.judge", "soccer.inspector"}
    assert tournament.default_roles_for_self_added is False  # unticked box posts nothing


def test_settings_form_shows_current_values(host_client, tournament):
    _narrow(tournament, ["rescue.judge"])
    html = host_client.get(_url("edit", tournament)).content.decode()
    boxes = [line for line in html.splitlines() if 'name="default_roles"' in line]
    assert len(boxes) == len(DEFAULTS)  # a committee role or Referee is never a default
    assert [b for b in boxes if "checked" in b] and len([b for b in boxes if "checked" in b]) == 1
    assert 'name="default_roles_for_self_added"' in html


def test_settings_form_groups_the_default_roles_by_sport_and_says_who_they_apply_to(
    host_client, tournament
):
    response = host_client.get(_url("edit", tournament))
    html = response.content.decode()
    assert "Applies to every person added to this tournament" in html
    group = html[html.index('id="id_default_roles"') :]
    # VA-05: Rescue, OnStage, Soccer, omitting disciplines with no grantable roles; never a
    # committee role nor Referee.
    judge, inspector = ROLES["rescue.judge"].label, ROLES["soccer.inspector"].display_label
    assert group.index(">Rescue<") < group.index(judge) < group.index(">Soccer<")
    assert group.index(">Soccer<") < group.index(inspector)
    choices = response.context["form"].fields["default_roles"].choices
    assert {key for _sport, options in choices for key, _ in options} == DEFAULTS
    assert "(Soccer)" not in html


def test_the_default_roles_pick_list_names_each_role_as_it_is_called_here(host_client, tournament):
    inspector = permission_role(tournament, "soccer.inspector")
    inspector.name = "Bot desk"
    inspector.save(update_fields=["name"])
    choices = host_client.get(_url("edit", tournament)).context["form"].fields["default_roles"]
    labels = {key: name for _, group in choices.choices for key, name in group}
    assert labels["soccer.inspector"] == "Bot desk"
    assert labels["rescue.judge"] == "Rescue judge"


def test_the_referee_role_is_no_default_and_not_on_the_start_list(tournament):
    from core.people.service import referee_role

    referee = referee_role(tournament)
    start_role_list(tournament)
    assert referee not in tournament.default_roles.all()
    tournament.default_roles.add(referee)  # an older list may still hold it
    assert referee not in default_roles_for(tournament, self_added=False)
    assert referee not in default_roles_given_by(tournament, None)
