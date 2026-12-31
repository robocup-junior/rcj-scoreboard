from datetime import timedelta

import pytest
from django.utils import timezone

from core.enquiries.models import Enquiry
from core.models import TeamContact
from core.site_tasks import tournaments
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
    tournament = TournamentFactory(is_archived=archived)
    _contact(tournament, phone=phone, keep_after_archive=keep)
    expected = [f"archived_personal_data:{tournament.pk}"] if shown else []
    assert _keys(timezone.now()) == expected


def test_archived_personal_data_needs_deleting_on():
    tournament = TournamentFactory(is_archived=True)
    _contact(tournament, phone="+491")
    assert _keys(timezone.now()) == []


def test_archived_personal_data_switched_off(archive_deletes_data):
    _contact(TournamentFactory(is_archived=True), phone="+491")
    assert _keys(timezone.now(), _kinds("archived_personal_data")) == []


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
