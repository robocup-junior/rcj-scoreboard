"""Tests for core.nav — the safe-next helper used by the guided
'no dead-end' navigation round-trip.

``safe_next_url`` is the open-redirect gate: it returns a caller-supplied
``next`` URL ONLY when it points at the same host (so an attacker cannot
smuggle an off-site redirect through the query string).
"""

import pytest
from django.test import RequestFactory

from core.nav import append_next, safe_next_url

pytestmark = pytest.mark.django_db


def test_safe_next_accepts_same_host_relative_path():
    request = RequestFactory().get("/somewhere/", {"next": "/t/foo/leagues/IR/venues/"})
    assert safe_next_url(request) == "/t/foo/leagues/IR/venues/"


def test_safe_next_reads_from_post_first():
    request = RequestFactory().post("/somewhere/", {"next": "/post/target/"})
    assert safe_next_url(request) == "/post/target/"


def test_safe_next_rejects_absolute_external_url():
    request = RequestFactory().get("/somewhere/", {"next": "https://evil.com/phish"})
    assert safe_next_url(request) is None


def test_safe_next_rejects_protocol_relative_url():
    request = RequestFactory().get("/somewhere/", {"next": "//evil.com/phish"})
    assert safe_next_url(request) is None


def test_safe_next_returns_none_when_absent():
    request = RequestFactory().get("/somewhere/")
    assert safe_next_url(request) is None


def test_safe_next_returns_none_for_empty_value():
    request = RequestFactory().get("/somewhere/", {"next": ""})
    assert safe_next_url(request) is None


def test_append_next_adds_querystring():
    assert append_next("/target/", "/back/here/") == "/target/?next=/back/here/"


def test_append_next_encodes_reserved_and_non_ascii_chars():
    """append_next uses the same encoding as the url_with_next template tag
    (quote with ``/`` kept literal), so Python-built and template-built
    links are byte-identical."""
    assert append_next("/target/", "/back/?page=2&q=a=b&city=košice") == (
        "/target/?next=/back/%3Fpage%3D2%26q%3Da%3Db%26city%3Dko%C5%A1ice"
    )


def test_append_next_noop_when_next_is_none():
    assert append_next("/target/", None) == "/target/"


@pytest.mark.django_db
def test_url_with_next_tag_appends_only_when_next_present():
    """The url_with_next tag reverses the view and appends ?next= only
    when next_url is in context — the single place link-building lives."""
    from django.template import Context, Template

    tpl = Template("{% load nav_extras %}{% url_with_next 'tournament:referee_list' slug='demo' %}")
    with_next = tpl.render(Context({"next_url": "/back/to/autoplace/"}))
    assert with_next == "/t/demo/referees/?next=/back/to/autoplace/"
    without = tpl.render(Context({"next_url": None}))
    assert without == "/t/demo/referees/"


@pytest.mark.django_db
def test_url_with_next_tag_encoding_locked_for_reserved_and_non_ascii_chars():
    """Locks the exact byte encoding of the rendered href: querystring
    delimiters (?, &, =) are percent-encoded, ``/`` stays literal, and
    non-ASCII is UTF-8 percent-encoded — captured from the original
    urlencode-filter implementation so the append_next delegation cannot
    silently change rendered links."""
    from django.template import Context, Template

    tpl = Template("{% load nav_extras %}{% url_with_next 'tournament:referee_list' slug='demo' %}")
    rendered = tpl.render(Context({"next_url": "/back/?page=2&q=a=b&city=košice"}))
    assert rendered == ("/t/demo/referees/?next=/back/%3Fpage%3D2%26q%3Da%3Db%26city%3Dko%C5%A1ice")
