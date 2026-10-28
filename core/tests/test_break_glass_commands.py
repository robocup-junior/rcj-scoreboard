"""The break-glass management commands that replace Django admin in production."""

import io
import logging

import pytest
from auditlog.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.db.models.signals import post_delete, post_save

from core import audit
from core.activity import who_label
from core.models import RegionAdmin, StaffGrant, Tournament, TournamentMembership
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

User = get_user_model()


def run(*args):
    out = io.StringIO()
    call_command(*args, stdout=out, stderr=io.StringIO(), no_color=True)
    return out.getvalue()


@pytest.fixture
def cli_log(caplog):
    caplog.set_level(logging.INFO, logger="core.break_glass")
    return lambda: [r for r in caplog.records if r.name == "core.break_glass"]


# --- one world, every write action ------------------------------------------------


@pytest.fixture
def world():
    tournament = TournamentFactory(slug="cup", region="global", is_archived=True)
    known = UserFactory(email="known@example.test", first_name="Ana", last_name="Novak")
    RegionAdminFactory(user=known, region="germany")
    TournamentMembershipFactory(user=known, tournament=tournament)
    UserFactory(email="admin@example.test", is_superuser=True, is_staff=True)
    return tournament


# Each write action, run against ``world``: every one of them changes something.
WRITES = [
    ("site_admin", "grant", "new@example.test"),
    ("site_admin", "grant", "known@example.test"),
    ("site_admin", "revoke", "admin@example.test"),
    ("region_admin", "grant", "new@example.test", "france"),
    ("region_admin", "grant", "known@example.test", "france"),
    ("region_admin", "revoke", "known@example.test", "germany"),
    ("region_admin", "revoke", "known@example.test"),
    ("user", "deactivate", "known@example.test"),
    ("user", "reactivate", "known@example.test"),  # deactivated first, below
    ("user", "set-email", "known@example.test", "renamed@example.test"),
    ("user", "set-name", "known@example.test", "Ana", "Kovač"),
    ("tournament", "host", "add", "cup", "new@example.test"),
    ("tournament", "host", "remove", "cup", "known@example.test"),
    ("tournament", "unarchive", "cup"),
    ("tournament", "set-region", "cup", "germany"),
]


def _snapshot():
    """Everything the commands can write, as plain values."""
    return {
        "users": sorted(
            User.objects.values_list(
                "email", "first_name", "last_name", "is_active", "is_staff", "is_superuser"
            )
        ),
        "regions": sorted(RegionAdmin.objects.values_list("user__email", "region")),
        "hosts": sorted(TournamentMembership.objects.values_list("user__email", "tournament")),
        "tournaments": sorted(
            Tournament.objects.values_list("slug", "region", "is_archived", "archived_at")
        ),
        "grants": StaffGrant.objects.count(),
        "log": LogEntry.objects.count(),
    }


def _prepare(args):
    if args[:2] == ("user", "reactivate"):
        User.objects.filter(email=args[2]).update(is_active=False)


@pytest.mark.parametrize("args", WRITES, ids=" ".join)
def test_dry_run_writes_nothing(world, cli_log, args):
    _prepare(args)
    before = _snapshot()
    out = run(*args, "--dry-run")
    assert _snapshot() == before
    assert "Would " in out
    assert out.rstrip().endswith("DRY RUN: nothing written.")
    assert cli_log() == []


@pytest.mark.parametrize("args", WRITES, ids=" ".join)
def test_each_write_is_logged_and_idempotent(world, cli_log, args):
    _prepare(args)
    before = _snapshot()
    first = run(*args)
    assert _snapshot() != before
    assert "Done:" in first
    records = cli_log()
    assert records, "a write left no core.break_glass log line"
    assert {r.via for r in records} == {"cli"}
    assert {r.command for r in records} == {" ".join(args[: 3 if args[1] == "host" else 2])}
    # The same command again finds the state already there.
    after = _snapshot()
    second = run(*args)
    assert "nothing changed" in second
    assert _snapshot() == after
    assert len(cli_log()) == len(records)


def test_log_line_names_the_command_and_change(world, cli_log):
    run("user", "set-name", "known@example.test", "Ana", "Kovač")
    (record,) = cli_log()
    assert record.command == "user set-name"
    assert record.operation == "update"
    assert record.target == "account known@example.test"
    assert record.changes == {"last_name": ["Novak", "Kovač"]}


# --- site_admin ----------------------------------------------------------------------


def test_site_admin_grant_creates_a_passwordless_superuser():
    out = run("site_admin", "grant", "  New@Example.TEST ")
    user = User.objects.get(email="new@example.test")
    assert (user.is_superuser, user.is_staff, user.is_active) == (True, True, True)
    assert not user.has_usable_password()
    assert "Create account new@example.test" in out


def test_site_admin_grant_promotes_an_existing_account():
    UserFactory(email="known@example.test")
    out = run("site_admin", "grant", "known@example.test")
    assert User.objects.get(email="known@example.test").is_superuser
    assert "is_superuser: False -> True" in out


def test_site_admin_grant_refuses_a_deactivated_account():
    UserFactory(email="gone@example.test", is_active=False)
    with pytest.raises(CommandError, match="user reactivate"):
        run("site_admin", "grant", "gone@example.test")
    assert not User.objects.get(email="gone@example.test").is_superuser


def test_site_admin_grant_refuses_a_bad_email():
    with pytest.raises(CommandError, match="not a valid email"):
        run("site_admin", "grant", "not-an-email")
    assert not User.objects.exists()


def test_site_admin_revoke_clears_staff_and_warns_when_none_is_left():
    UserFactory(email="admin@example.test", is_superuser=True, is_staff=True)
    out = run("site_admin", "revoke", "admin@example.test")
    user = User.objects.get(email="admin@example.test")
    assert (user.is_superuser, user.is_staff) == (False, False)
    assert "No active site admin is left" in out


def test_site_admin_revoke_of_an_unknown_email_fails():
    with pytest.raises(CommandError, match="No account"):
        run("site_admin", "revoke", "nobody@example.test")


def test_site_admin_list():
    UserFactory(email="b@example.test", is_superuser=True, is_staff=True, is_active=False)
    UserFactory(email="a@example.test", is_superuser=True, is_staff=True, first_name="Ana")
    UserFactory(email="staff@example.test", is_staff=True)
    lines = run("site_admin", "list").splitlines()
    assert lines == ["a@example.test  (Ana)", "b@example.test  [deactivated: holds no rights]"]


# --- region_admin --------------------------------------------------------------------


def test_region_admin_grant_validates_the_region():
    with pytest.raises(CommandError, match="Unknown region 'narnia'"):
        run("region_admin", "grant", "new@example.test", "narnia")
    assert not User.objects.exists()


def test_region_admin_revoke_without_a_region_revokes_every_region():
    user = UserFactory(email="known@example.test")
    RegionAdminFactory(user=user, region="germany")
    RegionAdminFactory(user=user, region="france")
    RegionAdminFactory(region="france")
    out = run("region_admin", "revoke", "known@example.test")
    assert not RegionAdmin.objects.filter(user=user).exists()
    assert RegionAdmin.objects.count() == 1
    assert out.count("Delete region admin") == 2


def test_region_admin_list_filters():
    RegionAdminFactory(user=UserFactory(email="a@example.test"), region="germany")
    RegionAdminFactory(user=UserFactory(email="b@example.test"), region="france")
    assert "a@example.test" in run("region_admin", "list")
    assert "b@example.test" in run("region_admin", "list")
    only_b = run("region_admin", "list", "--region", "france")
    assert "b@example.test" in only_b and "a@example.test" not in only_b
    only_a = run("region_admin", "list", "a@example.test")
    assert "a@example.test" in only_a and "b@example.test" not in only_a


# --- user ----------------------------------------------------------------------------


def test_user_show_lists_what_the_account_holds(world):
    StaffGrant.objects.create(
        user=User.objects.get(email="known@example.test"), tournament=world, role="soccer.inspector"
    )
    out = run("user", "show", "known@example.test")
    assert "name:        Ana Novak" in out
    assert "region admin: germany" in out
    assert "host of:     cup" in out
    assert "staff roles: cup: soccer.inspector" in out


def test_user_set_email_refuses_an_address_that_has_its_own_account():
    UserFactory(email="a@example.test")
    UserFactory(email="b@example.test")
    with pytest.raises(CommandError, match="accounts are not merged"):
        run("user", "set-email", "a@example.test", "B@example.test")
    assert User.objects.filter(email="a@example.test").exists()


def test_user_set_email_normalises_the_new_address():
    UserFactory(email="a@example.test")
    run("user", "set-email", "a@example.test", "New@Example.TEST")
    assert User.objects.filter(email="new@example.test").exists()


# --- tournament ----------------------------------------------------------------------


def test_tournament_changes_show_in_activity_marked_cli(world):
    run("tournament", "unarchive", "cup")
    run("tournament", "set-region", "cup", "germany")
    world.refresh_from_db()
    assert (world.is_archived, world.archived_at, world.region) == (False, None, "germany")
    entries = LogEntry.objects.get_for_object(world).filter(action=LogEntry.Action.UPDATE)
    unarchived, moved = entries.order_by("pk")
    assert unarchived.changes_dict["is_archived"] == ["True", "False"]
    assert moved.changes_dict["region"] == ["global", "germany"]
    for entry in (unarchived, moved):
        assert entry.additional_data["via"] == "cli"
        assert entry.additional_data["tournament_id"] == world.pk
        assert who_label(entry) == "Server command line"


def test_tournament_set_region_validates_the_region(world):
    with pytest.raises(CommandError, match="Unknown region"):
        run("tournament", "set-region", "cup", "atlantis")


def test_tournament_unknown_slug_fails():
    with pytest.raises(CommandError, match="No tournament"):
        run("tournament", "unarchive", "nope")


def test_tournament_host_add_creates_the_account(world):
    run("tournament", "host", "add", "cup", "new@example.test")
    user = User.objects.get(email="new@example.test")
    assert TournamentMembership.objects.filter(user=user, tournament=world, role="host").exists()
    assert not user.has_usable_password()


@pytest.mark.parametrize(
    "args, model, signal",
    [
        (("tournament", "host", "add", "cup", "new@example.test"), TournamentMembership, post_save),
        (
            ("tournament", "host", "remove", "cup", "known@example.test"),
            TournamentMembership,
            post_delete,
        ),
        (("region_admin", "grant", "known@example.test", "france"), RegionAdmin, post_save),
        (("region_admin", "revoke", "known@example.test"), RegionAdmin, post_delete),
    ],
    ids=lambda v: " ".join(v) if isinstance(v, tuple) else None,
)
def test_role_writes_go_through_signals_marked_cli(world, args, model, signal):
    """Hosts and region admins are not audited yet; once they are, these writes are logged
    with ``via: "cli"``, because they save and delete through the model and its signals."""
    seen = []

    def receiver(sender, instance, **kwargs):
        seen.append(audit._MARKERS.get())

    signal.connect(receiver, sender=model, dispatch_uid="test_break_glass")
    try:
        run(*args)
    finally:
        signal.disconnect(sender=model, dispatch_uid="test_break_glass")
    assert seen and all(markers == {"via": "cli"} for markers in seen)
