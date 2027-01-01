from datetime import UTC, datetime, timedelta
from importlib import import_module

import pytest
from django.apps import apps
from django.core.management import call_command
from django.utils import timezone

from core.enquiries.models import Enquiry
from core.models import TeamContact, Tournament
from core.site_tasks import tournaments
from core.teams import contact_retention
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from tests.helpers import site_rules

pytestmark = pytest.mark.django_db


def _kinds(*off):
    return site_rules(*off)


def _keys(now, rules=None):
    return [item.key for item in tournaments.tasks(now, rules or site_rules())]


def _contact(tournament, **fields):
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    if fields.get("phone") or fields.get("keep_after_archive"):
        fields.setdefault("consent_at", timezone.now())
    return TeamContact.objects.create(team=team, email="c@example.org", **fields)


def _flagged(**fields):
    """An archived tournament that may still hold personal data."""
    return TournamentFactory(**{"is_archived": True, "archived_without_deletion": True, **fields})


@pytest.mark.parametrize(
    ("archived", "phone", "keep", "shown"),
    [
        (True, "+491", False, True),
        (True, "", False, False),  # nothing left to delete
        (True, "+491", True, False),  # the contact asked to be kept
        (False, "+491", False, False),  # not archived
    ],
)
def test_archived_personal_data(archive_deletes_data, archived, phone, keep, shown):
    tournament = _flagged(is_archived=archived)
    _contact(tournament, phone=phone, keep_after_archive=keep)
    expected = [f"archived_personal_data:{tournament.pk}"] if shown else []
    assert _keys(timezone.now()) == expected


def test_archived_personal_data_needs_deleting_on():
    tournament = _flagged()
    _contact(tournament, phone="+491")
    assert _keys(timezone.now()) == []


def test_archived_personal_data_switched_off(archive_deletes_data):
    _contact(_flagged(), phone="+491")
    assert _keys(timezone.now(), _kinds("archived_personal_data")) == []


def test_an_unflagged_archive_is_not_examined(archive_deletes_data, monkeypatch):
    _contact(_flagged(archived_without_deletion=False), phone="+491")
    monkeypatch.setattr("core.teams.contact_retention.kept_data", pytest.fail)
    assert _keys(timezone.now()) == []


def test_the_schedulers_first_pass_of_the_day_unflags_the_emptied_archives():
    empty, holding = _flagged(), _flagged()
    _contact(holding, phone="+491")

    def flags():
        return [Tournament.objects.get(pk=t.pk).archived_without_deletion for t in (empty, holding)]

    call_command("send_due_notifications", "--manual")
    assert flags() == [True, True]
    call_command("send_due_notifications")
    assert flags() == [False, True]
    empty.refresh_from_db()
    empty.archived_without_deletion = True
    empty.save()
    call_command("send_due_notifications")  # the same day: not looked at again
    assert flags() == [True, True]


def test_a_failing_archive_check_does_not_stop_the_others(monkeypatch, caplog):
    failing, empty = _flagged(), _flagged()
    real = contact_retention.clear_kept_flag

    def clear(tournament):
        if tournament.pk == failing.pk:
            raise RuntimeError("boom")
        real(tournament)

    monkeypatch.setattr(contact_retention, "clear_kept_flag", clear)
    tournaments.clear_emptied_archives()
    empty.refresh_from_db()
    assert not empty.archived_without_deletion
    assert f"tournament {failing.pk} failed" in caplog.text


def test_the_migration_flags_the_archives_from_before_archiving_deleted_everything():
    migration = import_module("core.migrations.0033_site_tasks")
    cutoff = datetime(2026, 12, 21, tzinfo=UTC)
    rows = [
        (True, cutoff - timedelta(seconds=1), True),
        (True, cutoff, False),
        (False, None, False),
    ]
    made = [TournamentFactory(is_archived=archived, archived_at=at) for archived, at, _ in rows]

    migration.flag_old_archives(apps, None)

    for tournament, (_, _, flagged) in zip(made, rows, strict=True):
        tournament.refresh_from_db()
        assert tournament.archived_without_deletion is flagged


def _question(**fields):
    """A question; the tests look at it from ``_after`` it was asked."""
    return Enquiry.objects.create(source=Enquiry.Source.FORM, from_email="a@example.org", **fields)


def _after(enquiry, seconds):
    return enquiry.created_at + timedelta(seconds=seconds)


@pytest.mark.parametrize(("waited", "shown"), [(3601, True), (3600, False)])
def test_orphan_question_after_limit(waited, shown):
    enquiry = _question()
    items = tournaments.tasks(_after(enquiry, waited), site_rules())
    if shown:
        assert [item.covers for item in items] == [
            (f"orphan_question:{enquiry.pk}:{enquiry.created_at.isoformat()}",)
        ]
    else:
        assert items == []


@pytest.mark.parametrize(
    "fields",
    [
        {"awaits_staff": False},
        {"status": Enquiry.Status.RESOLVED},
        {"tournament": "tournament"},
    ],
)
def test_orphan_question_not_waiting(tournament, fields):
    if "tournament" in fields:
        fields = {"tournament": tournament}
    enquiry = _question(**fields)
    assert _keys(_after(enquiry, 86400)) == []


def test_orphan_question_covers_each_question():
    first, second = _question(), _question()
    [item] = tournaments.tasks(_after(second, 7200), site_rules())
    assert [key.split(":")[1] for key in item.covers] == [str(first.pk), str(second.pk)]


def test_orphan_question_switched_off():
    enquiry = _question()
    assert _keys(_after(enquiry, 86400), _kinds("orphan_question")) == []
