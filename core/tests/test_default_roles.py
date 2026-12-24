"""Default roles for people added to a tournament (#413)."""

import io
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.forms.volunteer import VolunteerForm
from core.models import (
    OutboundEmail,
    Person,
    Role,
    RoleAssignment,
    Tournament,
    TournamentMembership,
)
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
from core.people.service import link_people, permission_role, person_for, referee_role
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


def test_a_tournament_made_by_create_has_its_builtin_roles_default_list_and_log():
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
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
    # One create entry per built-in role; no request here, so the system wrote them.
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Role),
        action=LogEntry.Action.CREATE,
        additional_data__tournament_id=tournament.pk,
    )
    assert sorted(entries.values_list("object_pk", flat=True)) == sorted(
        str(pk) for pk in tournament.roles.values_list("pk", flat=True)
    )
    assert entries.count() == len(ROLES) + 1
    assert {e.additional_data["source"] for e in entries} == {"system"}
    # ensure_builtin_roles creates only what is missing ...
    kept = permission_role(tournament, "soccer.inspector")
    tournament.roles.exclude(pk=kept.pk).delete()
    roles = ensure_builtin_roles(tournament)
    assert set(roles) == {*ROLES, "Soccer: Referee"}
    assert roles["soccer.inspector"] == kept
    assert tournament.roles.count() == len(ROLES) + 1
    # ... and reports a name taken by a plain role.
    tournament.roles.filter(permission="soccer.inspector").delete()
    Role.objects.create(tournament=tournament, name=ROLES["soccer.inspector"].display_label)
    with pytest.raises(ValidationError, match="already exists"):
        ensure_builtin_roles(tournament)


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


def test_the_default_role_rules(tournament, host, soccer_chair, rf):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    roles = default_roles_for(tournament, self_added=False)
    assert [role.permission for role in roles] == [k for k in ROLES if k in DEFAULTS]
    assert not any(role.is_referee for role in roles)
    assert tournament.default_roles_for_self_added is True
    # The referee role is no default and not on the start list.
    referee = referee_role(tournament)
    start_role_list(tournament)
    assert referee not in tournament.default_roles.all()
    # Committee scoping leaves out committee roles and the other sport.
    assert set(default_keys_given_by(tournament, soccer_chair)) == SOCCER_DEFAULTS
    # A committee or referee role left in an older default list is never a default.
    tournament.default_roles.add(referee, *(permission_role(tournament, k) for k in ALL - DEFAULTS))
    assert referee not in default_roles_for(tournament, self_added=False)
    assert referee not in default_roles_given_by(tournament, None)
    assert set(default_keys_given_by(tournament, None)) == DEFAULTS
    assert set(default_keys_given_by(tournament, host)) == DEFAULTS
    # A default role without a permission set is given only by an organizer.
    desk = Role.objects.create(tournament=tournament, name="Desk")
    tournament.default_roles.add(desk)
    assert desk in default_roles_for(tournament, self_added=False)
    assert "" not in default_keys_given_by(tournament, host)  # a tick list posts keys only
    user = UserFactory(email="new@example.test")
    holder = person_for(user, tournament)
    assert desk not in grant_default_roles(None, holder, actor=soccer_chair)
    assert desk in grant_default_roles(None, holder, actor=host)
    assert RoleAssignment.objects.filter(person__user=user, role=desk).exists()
    # Self-added people follow the setting; host-added ones are unaffected.
    assert default_keys_given_by(tournament, host, added_by=SELF_ADDED)
    tournament.default_roles_for_self_added = False
    tournament.save()
    assert default_keys_given_by(tournament, host, added_by=SELF_ADDED) == []
    assert default_keys_given_by(tournament, host)
    # An inactive account gets none.
    inactive = UserFactory(is_active=False)
    holder = PersonFactory(tournament=tournament, user=inactive)
    assert grant_default_roles(rf.get("/"), holder) == []
    assert not RoleAssignment.objects.filter(person__user=inactive).exists()
    # Roles come from a role assignment on the person, never from the sign-in itself.
    ref = RefereeFactory(tournament=tournament, person__email="ref@example.test")
    ref_user = UserFactory(email="ref@example.test")
    assert link_people(ref_user) == [ref.person]
    assert not permission_assignments(tournament, ref_user).exists()


# -- volunteer manager ----------------------------------------------------------


def _offered(form) -> set[str]:
    """The permission keys the Add person form's role list offers."""
    choices = form.fields["assigned_roles"].choices
    return {value for _group, options in choices for value, _ in options if value in ROLES}


def test_host_adds_a_person_with_the_default_roles_ticked(host_client, tournament, host):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    page = host_client.get(_url("person_create", tournament))
    form = page.context["form"]
    assert _offered(form) == ALL  # never offers host
    assert set(form.fields["assigned_roles"].initial) == DEFAULTS
    assert form.fields["link_account"].initial is True
    html = page.content.decode()
    assert html.count('name="assigned_roles"') >= len(ROLES)
    ticked = [
        line for line in html.splitlines() if 'name="assigned_roles"' in line and "checked" in line
    ]
    assert len(ticked) == len(DEFAULTS)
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
    assert _held(tournament, "ada@example.org") == set(keep), "an untick is honoured"
    assert OutboundEmail.objects.count() == 1
    assert "Soccer committee" in OutboundEmail.objects.get().html_body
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
    assert OutboundEmail.objects.count() == 2, "one mail per person"
    # The new volunteer form pre-ticks only the narrowed set; editing does not pre-tick.
    _narrow(tournament, ["rescue.judge"])
    form = VolunteerForm(tournament=tournament, actor=host)
    assert form.fields["assigned_roles"].initial == ["rescue.judge"]
    volunteer = Person.objects.create(
        tournament=tournament, first_name="A", last_name="B", email="a@example.test"
    )
    form = VolunteerForm(tournament=tournament, actor=host, instance=volunteer)
    assert not form.fields["assigned_roles"].initial


@pytest.mark.sweep
def test_a_committee_add_person_only_offers_ticks_and_grants_roles_it_can_grant(
    client, tournament, soccer_chair
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    client.force_login(soccer_chair)
    form = client.get(_url("person_create", tournament)).context["form"]
    assert _offered(form) == SOCCER_PEER
    assert set(form.fields["assigned_roles"].initial) == SOCCER_DEFAULTS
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


def test_the_import_preview_pre_ticks_the_defaults_and_lists_who_is_mailed(host_client, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    preview = host_client.post(_url("people_import", tournament), {"csv_file": _upload(*ROWS)})
    html = preview.content.decode()
    assert html.count('name="default_roles"') == len(DEFAULTS)  # never a committee role
    for key in DEFAULTS:
        assert f'value="{key}" checked' in html, key
    # The default roles count as staff grants, which the host confirms with a tick.
    summary = preview.context["summary"]
    assert summary["staff_grants"] == len(DEFAULTS) and summary["new_accounts"] == 1
    assert 'name="confirm_staff"' in html
    assert "Judy J &lt;judy@example.test&gt;" in html
    assert "new account" in html
    assert "Nomail" in html  # in the table of rows ...
    assert "Nomail N &lt;" not in html  # ... but not in the list of people to be emailed
    UserFactory(email="known@example.test")
    kay = {"first_name": "Kay", "last_name": "K", "email": "known@example.test"}
    html = host_client.post(
        _url("people_import", tournament), {"csv_file": _upload(*ROWS, kay)}
    ).content.decode()
    assert "Kay K &lt;known@example.test&gt;" in html
    assert "has an account" in html
    assert "2 new volunteers with an email" in html
    # Without the staff tick nothing is granted, and nothing is imported.
    post_confirm(host_client, tournament)
    assert not Person.objects.exists()
    assert not permission_assignments(tournament).exists()


def test_an_import_grants_the_chosen_default_roles_to_new_volunteers_with_an_email_only(
    host_client, tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    _import(host_client, tournament, ROWS)
    assert _held(tournament, "judy@example.test") == DEFAULTS
    assert Person.objects.get(first_name="Nomail").user_id is None
    assert OutboundEmail.objects.count() == 1
    # Unticked default roles are honoured.
    ann = {"first_name": "Ann", "last_name": "A", "email": "ann@example.test"}
    _import(
        host_client,
        tournament,
        [ann],
        default_roles_shown="1",
        default_roles=["rescue.judge", "soccer.inspector"],
    )
    assert _held(tournament, "ann@example.test") == {"rescue.judge", "soccer.inspector"}
    assert OutboundEmail.objects.count() == 2

    # The choices stay alongside a role from the file: with the staff tick and nothing chosen,
    # then without the tick (a 400 whose retry page carries the controls) and one chosen.
    for email, confirm_staff, selected in (
        ("bob@example.test", True, []),
        ("cy@example.test", False, ["rescue.judge"]),
    ):
        row = {"first_name": email.split("@")[0], "last_name": "X", "email": email}
        row["assigned_roles"] = "Robot inspector"
        host_client.post(_url("people_import", tournament), {"csv_file": _upload(row)})
        payload = {"default_roles_shown": "1", "default_roles": selected}
        if confirm_staff:
            payload["confirm_staff"] = "on"
        before = OutboundEmail.objects.count()
        response = post_confirm(host_client, tournament, payload)
        if not confirm_staff:
            assert response.status_code == 400
            assert not Person.objects.filter(email=email).exists()
            assert OutboundEmail.objects.count() == before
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
        assert _held(tournament, email) == expected
        assert OutboundEmail.objects.count() == before + 1
        for key, role in ROLES.items():
            assert (role.display_label in OutboundEmail.objects.first().html_body) == (
                key in expected
            )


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


@pytest.mark.sweep
def test_the_settings_form_shows_groups_and_saves_the_default_roles(host_client, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    _narrow(tournament, ["rescue.judge"])
    inspector = permission_role(tournament, "soccer.inspector")
    inspector.name = "Bot desk"
    inspector.save(update_fields=["name"])
    response = host_client.get(_url("edit", tournament))
    html = response.content.decode()
    boxes = [line for line in html.splitlines() if 'name="default_roles"' in line]
    assert len(boxes) == len(DEFAULTS)  # a committee role or Referee is never a default
    assert len([b for b in boxes if "checked" in b]) == 1
    assert 'name="default_roles_for_self_added"' in html
    group = html[html.index('id="id_default_roles"') :]
    # VA-05: Rescue, OnStage, Soccer, omitting disciplines with no grantable roles; never a
    # committee role nor Referee; each role as it is called in this tournament.
    judge = ROLES["rescue.judge"].label
    assert group.index(">Rescue<") < group.index(judge) < group.index(">Soccer<")
    assert group.index(">Soccer<") < group.index("Bot desk")
    choices = response.context["form"].fields["default_roles"].choices
    assert {key for _sport, options in choices for key, _ in options} == DEFAULTS
    labels = {key: name for _, group in choices for key, name in group}
    assert labels["soccer.inspector"] == "Bot desk"
    assert labels["rescue.judge"] == "Rescue judge"
    assert "(Soccer)" not in html
    # Saving takes the narrowed set and the switch ...
    response = host_client.post(
        _url("edit", tournament),
        _settings_post(tournament, default_roles=["rescue.judge", "soccer.inspector"]),
    )
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert _default_keys(tournament) == {"rescue.judge", "soccer.inspector"}
    assert tournament.default_roles_for_self_added is False  # unticked box posts nothing
    # ... and keeps a default role the form does not show.
    desk = Role.objects.create(tournament=tournament, name="Desk")
    tournament.default_roles.add(desk)
    host_client.post(
        _url("edit", tournament), _settings_post(tournament, default_roles=["rescue.judge"])
    )
    assert set(tournament.default_roles.all()) == {
        desk,
        Role.objects.get(tournament=tournament, permission="rescue.judge"),
    }
