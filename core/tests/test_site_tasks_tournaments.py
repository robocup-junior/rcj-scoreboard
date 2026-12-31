from datetime import timedelta

import pytest
from django.utils import timezone

from core.enquiries.models import Enquiry
from core.models import TeamContact
from core.site_tasks import tournaments
from core.site_tasks.limits import SiteRules, rules
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def _kinds(*off):
    return SiteRules({k.name: k for k in tournaments.KINDS if k.name not in off})


def _keys(now, site_rules=None):
    return [item.key for item in tournaments.tasks(now, site_rules or rules())]


def _contact(tournament, **fields):
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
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


def _question(created, **fields):
    enquiry = Enquiry.objects.create(
        source=Enquiry.Source.FORM, from_email="a@example.org", **fields
    )
    Enquiry.objects.filter(pk=enquiry.pk).update(created_at=created)
    return enquiry


@pytest.mark.parametrize(("waited", "shown"), [(3601, True), (3600, False)])
def test_orphan_question_after_limit(waited, shown):
    now = timezone.now()
    enquiry = _question(now - timedelta(seconds=waited))
    items = tournaments.tasks(now, rules())
    if shown:
        assert [item.covers for item in items] == [(f"orphan_question:{enquiry.pk}",)]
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
    _question(timezone.now() - timedelta(days=1), **fields)
    assert _keys(timezone.now()) == []


def test_orphan_question_covers_each_question():
    now = timezone.now()
    first = _question(now - timedelta(hours=2))
    second = _question(now - timedelta(hours=3))
    [item] = tournaments.tasks(now, rules())
    assert set(item.covers) == {f"orphan_question:{first.pk}", f"orphan_question:{second.pk}"}


def test_orphan_question_switched_off():
    now = timezone.now()
    _question(now - timedelta(days=1))
    assert _keys(now, _kinds("orphan_question")) == []
