"""Verify AUTH_USER_MODEL is reserved via a minimal core.User stub."""

import pytest
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser


def test_user_model_is_registered_under_core_user_label():
    # Uses Django's app registry directly — this is the layer
    # AUTH_USER_MODEL resolution actually queries, and it goes
    # through the same mechanism Django uses to look up the model
    # for `get_user_model()`.
    User = apps.get_model("core", "User")
    assert User._meta.label == "core.User"
    assert issubclass(User, AbstractUser)
    assert get_user_model() is User


@pytest.mark.django_db
def test_create_user_creates_a_row_via_the_initial_migration():
    # Behavioural test that both the stub class AND its
    # auto-generated 0001_initial migration actually create a
    # working table. A regression here (migration lost, stub
    # broken, AUTH_USER_MODEL misrouted) would surface as an
    # IntegrityError or OperationalError, not a class-identity
    # mismatch.
    User = get_user_model()
    user = User.objects.create_user(
        username="alice",
        email="alice@example.com",
        password="not-a-real-password",
    )
    assert user.pk is not None
    assert User.objects.filter(pk=user.pk).exists()
