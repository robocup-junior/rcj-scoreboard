"""Verify core.User model: email-as-username, external_ref."""

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.db import IntegrityError

from core.tests.factories import UserFactory


def test_user_model_is_registered_under_core_user_label():
    User = apps.get_model("core", "User")
    assert User._meta.label == "core.User"
    assert issubclass(User, AbstractUser)
    assert get_user_model() is User


def test_username_field_is_email():
    User = get_user_model()
    assert User.USERNAME_FIELD == "email"


@pytest.mark.django_db
def test_create_user_with_email_only():
    """User can be created with just an email — username not required."""
    User = get_user_model()
    user = User.objects.create_user(email="alice@example.test", password="x")
    assert user.pk is not None
    assert user.email == "alice@example.test"


@pytest.mark.django_db
def test_email_uniqueness_enforced():
    """Duplicate emails must raise IntegrityError at the DB level."""
    UserFactory(email="dupe@example.test")
    with pytest.raises(IntegrityError):
        UserFactory(email="dupe@example.test")


@pytest.mark.django_db
def test_external_ref_defaults_to_empty_dict():
    user = UserFactory()
    assert user.external_ref == {}


@pytest.mark.django_db
def test_external_ref_round_trips_arbitrary_json():
    payload = {
        "access_manager_member_id": "abc-123",
        "github_login": "alice",
        "nested": {"list": [1, 2, 3]},
    }
    user = UserFactory(external_ref=payload)
    user.refresh_from_db()
    assert user.external_ref == payload
