import pytest
from django.contrib.auth import authenticate
from django.db import IntegrityError

from core.models import User
from core.tests.facet_runner import rolled_back, run_facets
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def facet_create_user_needs_only_a_lowercased_email():
    first = User.objects.create_user(email="Alice@Example.TEST", password="x")
    second = User.objects.create_user(email="bob@example.test")
    assert first.email == "alice@example.test"
    assert str(first) == "alice@example.test"
    assert first.username == second.username == ""
    assert first.external_ref == {}
    assert (first.is_staff, first.is_superuser) == (False, False)


def facet_create_user_rejects_empty_email():
    with pytest.raises(ValueError, match=r"(?i)email"):
        User.objects.create_user(email="", password="x")


def facet_create_superuser_sets_flags():
    superuser = User.objects.create_superuser(email="su@example.test", password="x")
    assert (superuser.is_staff, superuser.is_superuser) == (True, True)


def facet_create_superuser_rejects_cleared_flag():
    for flag in ["is_staff", "is_superuser"]:
        with rolled_back((flag,)), pytest.raises(ValueError, match=flag):
            User.objects.create_superuser(email="su@example.test", password="x", **{flag: False})


def facet_email_is_unique_case_insensitively_at_db_level():
    for duplicate in ["alice@example.test", "ALICE@example.test"]:
        with rolled_back((duplicate,)):
            User.objects.create_user(email="alice@example.test")
            with pytest.raises(IntegrityError):
                User.objects.bulk_create([User(email=duplicate)])  # bypasses save() normalization


def facet_save_normalizes_email_and_coerces_null_external_ref():
    user = User(email="Bob@Example.TEST", external_ref=None)  # admin sends None when cleared
    user.save()
    user.refresh_from_db()
    assert user.email == "bob@example.test"
    assert user.external_ref == {}


def facet_authenticate_by_email_ignores_case():
    for login in ["login@example.test", "Login@Example.TEST"]:
        with rolled_back((login,)):
            created = User.objects.create_user(email="login@example.test", password="secret")
            assert authenticate(email=login, password="secret") == created


def facet_get_by_natural_key_raises_for_unknown_email():
    UserFactory()
    with pytest.raises(User.DoesNotExist):
        User.objects.get_by_natural_key("nobody@example.test")


def test_the_user_model_normalizes_and_authenticates_by_email():
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_create_user_needs_only_a_lowercased_email,
        facet_create_user_rejects_empty_email,
        facet_create_superuser_sets_flags,
        facet_create_superuser_rejects_cleared_flag,
        facet_email_is_unique_case_insensitively_at_db_level,
        facet_save_normalizes_email_and_coerces_null_external_ref,
        facet_authenticate_by_email_ignores_case,
        facet_get_by_natural_key_raises_for_unknown_email,
    )
