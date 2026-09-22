"""RefereeForm email -> Referee.user linking (create / link / clear)."""

import pytest
from django.contrib.auth import get_user_model

from core.forms.referee import RefereeForm
from core.tests.factories import TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**over):
    base = {"first_name": "Fabian", "last_name": "Weller", "active": True}
    base.update(over)
    return base


def test_blank_email_leaves_user_null():
    t = TournamentFactory()
    form = RefereeForm(data=_data(), tournament=t)
    assert form.is_valid(), form.errors
    ref = form.save()
    assert ref.user_id is None


def test_new_email_creates_unusable_password_user_and_links():
    t = TournamentFactory()
    form = RefereeForm(data=_data(email="Ref@Example.com"), tournament=t)
    assert form.is_valid(), form.errors
    ref = form.save()
    assert ref.user is not None
    assert ref.user.email == "ref@example.com"  # normalized
    assert not ref.user.has_usable_password()


def test_existing_email_links_without_duplicate_user():
    t = TournamentFactory()
    existing = UserFactory(email="ref@example.com")
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=t)
    assert form.is_valid(), form.errors
    ref = form.save()
    assert ref.user_id == existing.pk
    assert User.objects.filter(email__iexact="ref@example.com").count() == 1


def test_clearing_email_unlinks_on_edit():
    user = UserFactory(email="ref@example.com")
    ref = RefereeFactory(user=user)
    form = RefereeForm(data=_data(email=""), tournament=ref.tournament, instance=ref)
    assert form.is_valid(), form.errors
    saved = form.save()
    assert saved.user_id is None


def test_duplicate_link_in_same_tournament_is_rejected():
    t = TournamentFactory()
    user = UserFactory(email="ref@example.com")
    RefereeFactory(tournament=t, user=user)
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=t)
    assert not form.is_valid()
    assert "email" in form.errors


def test_initial_email_prefilled_from_linked_user_on_edit():
    user = UserFactory(email="ref@example.com")
    ref = RefereeFactory(user=user)
    form = RefereeForm(tournament=ref.tournament, instance=ref)
    assert form.fields["email"].initial == "ref@example.com"
