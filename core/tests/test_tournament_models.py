"""RegionAdmin, Tournament and TournamentMembership models."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import (
    JOIN_CODE_ALPHABET,
    JoinLink,
    Tournament,
    normalize_join_code,
)
from core.models import joining as core_models_joining
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

JULY_1 = datetime.date(2026, 7, 1)
JULY_5 = datetime.date(2026, 7, 5)
STAMP = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.UTC)


def _persist(tournament, how):
    if how == "full_clean":
        tournament.full_clean()
        return
    tournament.save(update_fields=["is_archived"] if how == "update_fields" else None)
    tournament.refresh_from_db()


@pytest.mark.sweep
def test_validation_archived_at_and_volunteer_requests():
    for field, overrides in (
        ("timezone", {"timezone": "../etc/passwd"}),
        ("region", {"region": "atlantis"}),
    ):
        with pytest.raises(ValidationError) as exc:
            TournamentFactory.build(**overrides).full_clean()
        assert field in exc.value.message_dict
    TournamentFactory.build(start_date=JULY_1, end_date=JULY_1).full_clean()

    membership = TournamentMembershipFactory.build(
        user=UserFactory(), tournament=TournamentFactory(), role="host"
    )
    membership.role = "invalid_role"
    with pytest.raises(ValidationError, match="role"):
        membership.full_clean()

    # archived_at follows is_archived, however the tournament is persisted: one axis at a time
    # from "archive it" (a fresh stamp), then "unarchive it" (cleared) and "keep it" (kept).
    for how, was_archived, archive, expected in [
        ("save", False, True, "fresh"),
        ("save", True, False, None),
        ("save", True, True, STAMP),
        ("full_clean", False, True, "fresh"),
        ("full_clean", True, False, None),
        ("update_fields", False, True, "fresh"),
        ("update_fields", True, False, None),
    ]:
        tournament = TournamentFactory(
            is_archived=was_archived, archived_at=STAMP if was_archived else None
        )
        tournament.is_archived = archive
        _persist(tournament, how)
        if expected == "fresh":
            assert tournament.archived_at not in (None, STAMP), (how, was_archived)
        else:
            assert tournament.archived_at == expected, (how, was_archived)

    # Volunteer requests are accepted by a public, unarchived tournament that has not turned them off.
    for overrides, accepts in [
        ({"is_public": True}, True),
        ({"is_public": False}, False),
        ({"is_public": True, "accept_volunteer_requests": False}, False),
        ({"is_public": True, "is_archived": True}, False),
    ]:
        assert TournamentFactory.build(**overrides).accepts_volunteer_requests is accepts, overrides


VIOLATIONS = {
    "tournament_slug_unique": lambda: TournamentFactory.create_batch(2, slug="dup"),
    "tournament_end_before_start": lambda: TournamentFactory(start_date=JULY_5, end_date=JULY_1),
    "archived_without_timestamp": lambda: Tournament.objects.filter(
        pk=TournamentFactory().pk
    ).update(is_archived=True, archived_at=None),
    "timestamp_without_archived": lambda: Tournament.objects.filter(
        pk=TournamentFactory().pk
    ).update(is_archived=False, archived_at=STAMP),
    "membership_role": lambda: TournamentMembershipFactory(role="superadmin"),
    "membership_unique": lambda: TournamentMembershipFactory.create_batch(
        2, user=UserFactory(), tournament=TournamentFactory()
    ),
    "region_admin_unique": lambda: RegionAdminFactory.create_batch(
        2, user=UserFactory(), region="germany"
    ),
}


@pytest.mark.sweep
def test_db_constraints():
    for make in VIOLATIONS.values():
        with pytest.raises(IntegrityError), transaction.atomic():
            make()


def test_join_codes(monkeypatch):
    assert not set("01OIL") & set(JOIN_CODE_ALPHABET)
    for raw, expected in [
        ("abcd2345", "ABCD2345"),
        (" abcd-2345 ", "ABCD2345"),
        ("ABCD 2345", "ABCD2345"),
        ("ABCD234", None),
        ("ABCD23456", None),
        ("ABCD2340", None),  # 0 is not in the alphabet
        ("", None),
        (None, None),
    ]:
        assert normalize_join_code(raw) == expected, raw

    # A link draws a fresh code, and recreate replaces it.
    tournament = TournamentFactory()
    link = JoinLink.create_for(tournament, label="Helpers")
    first = link.code
    assert len(first) == 8
    assert set(first) <= set(JOIN_CODE_ALPHABET)
    assert (link.label, link.auto_approve, link.active, list(link.roles.all())) == (
        "Helpers",
        False,
        True,
        [],
    )
    link.deactivate()
    link.refresh_from_db()
    assert link.revoked_at is not None and not link.active and link.code == first
    second = link.recreate()
    link.refresh_from_db()
    assert second != first and link.code == second
    assert link.active and link.revoked_at is None
    # A tournament may have several links.
    other = JoinLink.create_for(tournament, label="Helpers Saturday")
    assert other.code != link.code
    assert list(tournament.join_links.all()) == [link, other]

    # Create retries when the code is taken, and gives up after repeated clashes.
    draws = iter([second, "ABCDEFGH"])
    monkeypatch.setattr(core_models_joining, "generate_join_code", lambda: next(draws))
    assert JoinLink.create_for(TournamentFactory()).code == "ABCDEFGH"
    monkeypatch.setattr(core_models_joining, "generate_join_code", lambda: second)
    fresh = TournamentFactory()
    with pytest.raises(IntegrityError, match="unused join code"), transaction.atomic():
        JoinLink.create_for(fresh)
    assert not fresh.join_links.exists()
