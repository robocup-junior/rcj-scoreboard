"""E-mail addresses are compared in one way: case is ignored, every other letter counts."""

import pytest
from django.core import mail
from django.core.cache import cache
from django.db.models import OuterRef, Subquery

from core.models import User
from core.tests.auth_views_helpers import LOGIN_URL
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

STORED = "kiss@kiss.example"


@pytest.fixture(autouse=True)
def _fresh_limits():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize(
    ("typed", "same"),
    [
        ("kiss@kiss.example", True),
        ("KISS@Kiss.Example", True),
        ("kis@kiss.example", False),
        ("k\u0131ss@kiss.example", False),
        ("ki\u017fs@kiss.example", False),
    ],
)
def test_only_case_is_ignored(typed, same):
    UserFactory(email=STORED)
    assert User.objects.filter(email__iexact=typed).exists() is same


def test_columns_are_compared_the_same_way():
    UserFactory(email=STORED)
    UserFactory(email="k\u0131ss@kiss.example")
    same = User.objects.filter(email__iexact=OuterRef("email")).order_by("-pk").values("pk")[:1]
    found = User.objects.annotate(match=Subquery(same))
    assert all(user.match == user.pk for user in found)


def test_the_sign_in_mail_uses_the_address_of_the_account(client):
    UserFactory(email=STORED)
    client.post(LOGIN_URL, {"email": "KISS@Kiss.Example"})
    assert [message.to for message in mail.outbox] == [[STORED]]
    assert User.objects.count() == 1
