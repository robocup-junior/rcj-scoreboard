import pytest
from django.template import Context, Template
from django.test import RequestFactory

from core.nav import append_next, safe_next_url


@pytest.mark.parametrize(
    ("next_value", "expected"),
    [
        ("/t/foo/leagues/IR/venues/", "/t/foo/leagues/IR/venues/"),
        ("https://evil.com/phish", None),
        ("//evil.com/phish", None),
        ("", None),
        (None, None),
    ],
)
def test_safe_next_only_accepts_same_host(next_value, expected):
    params = {} if next_value is None else {"next": next_value}
    assert safe_next_url(RequestFactory().get("/somewhere/", params)) == expected


def test_safe_next_reads_post():
    request = RequestFactory().post("/somewhere/", {"next": "/post/target/"})
    assert safe_next_url(request) == "/post/target/"


def test_append_next():
    assert append_next("/target/", "/back/here/") == "/target/?next=%2Fback%2Fhere%2F"
    assert append_next("/target/", None) == "/target/"


def test_url_with_next_tag():
    template = Template(
        "{% load nav_extras %}{% url_with_next 'tournament:referee_list' slug='demo' %}"
    )
    with_next = template.render(Context({"next_url": "/back/to/autoplace/"}))
    assert with_next == "/t/demo/referees/?next=/back/to/autoplace/"
    assert template.render(Context({"next_url": None})) == "/t/demo/referees/"


def test_url_back_here_tag_returns_to_the_current_page():
    template = Template(
        "{% load nav_extras %}{% url_back_here 'tournament:referee_list' slug='demo' %}"
    )
    request = RequestFactory().get("/t/demo/inspection/", {"date": "2026-06-12"})
    rendered = template.render(Context({"request": request}))
    assert rendered == "/t/demo/referees/?next=/t/demo/inspection/%3Fdate%3D2026-06-12"
