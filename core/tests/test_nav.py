import pytest
from django.test import RequestFactory

from core.web.nav import safe_next_url

pytestmark = pytest.mark.sweep


@pytest.mark.parametrize(
    ("next_value", "expected"),
    [
        ("/t/foo/leagues/IR/fields/", "/t/foo/leagues/IR/fields/"),
        ("https://evil.com/phish", None),
        ("//evil.com/phish", None),
        ("http://testserver/t/foo/", "http://testserver/t/foo/"),
        ("x", None),  # redirect("x") looks for a view of that name
        ("", None),
        (None, None),
    ],
)
def test_safe_next_only_accepts_same_host(next_value, expected):
    params = {} if next_value is None else {"next": next_value}
    assert safe_next_url(RequestFactory().get("/somewhere/", params)) == expected
