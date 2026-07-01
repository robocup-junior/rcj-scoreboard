"""Verify core.User model: email-as-username, external_ref."""

import pytest
from django.apps import apps
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import AbstractUser
from django.db import IntegrityError

from core.tests.factories import UserFactory

# ---------------------------------------------------------------------------
# Model identity
# ---------------------------------------------------------------------------


def test_user_model_is_registered_under_core_user_label():
    User = apps.get_model("core", "User")
    assert User._meta.label == "core.User"
    assert issubclass(User, AbstractUser)
    assert get_user_model() is User


def test_username_field_is_email():
    User = get_user_model()
    assert User.USERNAME_FIELD == "email"


# ---------------------------------------------------------------------------
# create_user
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_user_with_email_only():
    """User can be created with just an email — username not required."""
    User = get_user_model()
    user = User.objects.create_user(email="alice@example.test", password="x")
    assert user.pk is not None
    assert user.email == "alice@example.test"


@pytest.mark.django_db
def test_create_user_rejects_empty_email():
    User = get_user_model()
    with pytest.raises(ValueError, match=r"(?i)email"):
        User.objects.create_user(email="", password="x")


@pytest.mark.django_db
def test_create_user_normalizes_email_case():
    """Full email is lowercased, not just the domain part."""
    User = get_user_model()
    user = User.objects.create_user(email="Alice@Example.TEST", password="x")
    assert user.email == "alice@example.test"


# ---------------------------------------------------------------------------
# create_superuser
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_superuser_sets_flags():
    User = get_user_model()
    su = User.objects.create_superuser(email="su@example.test", password="x")
    assert su.is_staff is True
    assert su.is_superuser is True


@pytest.mark.django_db
def test_create_superuser_rejects_is_staff_false():
    User = get_user_model()
    with pytest.raises(ValueError, match="is_staff"):
        User.objects.create_superuser(email="su@example.test", password="x", is_staff=False)


@pytest.mark.django_db
def test_create_superuser_rejects_is_superuser_false():
    User = get_user_model()
    with pytest.raises(ValueError, match="is_superuser"):
        User.objects.create_superuser(email="su@example.test", password="x", is_superuser=False)


# ---------------------------------------------------------------------------
# Email uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_email_uniqueness_enforced():
    """Duplicate emails must raise IntegrityError at the DB level."""
    UserFactory(email="dupe@example.test")
    with pytest.raises(IntegrityError):
        UserFactory(email="dupe@example.test")


@pytest.mark.django_db(transaction=True)
def test_email_case_insensitive_uniqueness_at_db_level():
    """The CI unique constraint prevents mixed-case email duplicates even
    when bypassing the manager's normalization (e.g. bulk_create)."""
    User = get_user_model()
    User.objects.create_user(email="alice@example.test", password="x")
    with pytest.raises(IntegrityError):
        # Bypass save() normalization by going through bulk_create
        User.objects.bulk_create([User(email="ALICE@example.test")])


# ---------------------------------------------------------------------------
# Username can be blank for multiple users
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_multiple_users_with_blank_username():
    """Two users with username='' must coexist (no unique constraint)."""
    u1 = UserFactory()
    u2 = UserFactory()
    assert u1.username == ""
    assert u2.username == ""
    assert u1.pk != u2.pk


# ---------------------------------------------------------------------------
# external_ref
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_external_ref_defaults_to_empty_dict():
    user = UserFactory()
    assert user.external_ref == {}


@pytest.mark.django_db
def test_save_coerces_none_external_ref_to_empty_dict():
    """The admin JSONField form turns a cleared textarea into None, but the
    column is NOT NULL. save() must restore {} rather than raise IntegrityError."""
    User = get_user_model()
    user = User(email="none-ref@example.test", external_ref=None)
    user.set_password("x")
    user.save()
    user.refresh_from_db()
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


# ---------------------------------------------------------------------------
# Authentication pipeline
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_get_by_natural_key_raises_for_nonexistent_email():
    """get_by_natural_key must raise User.DoesNotExist for unknown emails
    — this is the contract Django's auth backend depends on."""
    User = get_user_model()
    with pytest.raises(User.DoesNotExist):
        User.objects.get_by_natural_key("nobody@example.test")


@pytest.mark.django_db
def test_authenticate_with_email():
    """Full auth pipeline works with email as the login identifier."""
    User = get_user_model()
    User.objects.create_user(email="login@example.test", password="secret")
    user = authenticate(email="login@example.test", password="secret")
    assert user is not None
    assert user.email == "login@example.test"


@pytest.mark.django_db
def test_authenticate_is_case_insensitive():
    """Login with mixed-case email must find the lowercased DB row."""
    User = get_user_model()
    User.objects.create_user(email="alice@example.test", password="secret")
    user = authenticate(email="Alice@Example.TEST", password="secret")
    assert user is not None
    assert user.email == "alice@example.test"


# ---------------------------------------------------------------------------
# Model-level email normalization (bypass manager)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_save_normalizes_email():
    """Saving via the ORM (bypassing the manager) still lowercases email."""
    User = get_user_model()
    user = User(email="Bob@Example.TEST")
    user.set_password("x")
    user.save()
    user.refresh_from_db()
    assert user.email == "bob@example.test"


# ---------------------------------------------------------------------------
# __str__ representation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_str_returns_email():
    user = UserFactory()
    assert str(user) == user.email
