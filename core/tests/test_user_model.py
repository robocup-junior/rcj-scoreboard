"""Verify AUTH_USER_MODEL is reserved via a minimal core.User stub."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser


def test_auth_user_model_setting():
    assert settings.AUTH_USER_MODEL == "core.User"


def test_user_model_is_core_user_subclass_of_abstractuser():
    User = get_user_model()
    assert User.__module__ == "core.models"
    assert User.__name__ == "User"
    assert issubclass(User, AbstractUser)
