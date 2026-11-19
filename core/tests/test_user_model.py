import pytest
from django.contrib.auth import authenticate

from core.models import User

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("login", ["login@example.test", "Login@Example.TEST"])
def test_authenticate_by_email_ignores_case(login):
    created = User.objects.create_user(email="login@example.test", password="secret")
    assert authenticate(email=login, password="secret") == created
