"""Regression tests for the short URL redirect service
(core/shorturl.py) -- admin CRUD (superuser-only) + the public redirect.

Mirrors core/tests/test_mail.py's structure: permission-boundary tests
per view, then behavioural tests for the create/edit/delete/redirect
paths. Source parity: rcj-rescue-cms-1/routes/shortURL.js (public
redirect) + routes/api/shortURL.js (superuser CRUD).
"""

import pytest
from django.urls import reverse

from core.models import ShortLink
from core.tests.factories import ShortLinkFactory, UserFactory

pytestmark = [pytest.mark.django_db]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _superuser():
    return UserFactory(is_superuser=True, is_staff=True)


def _list_url():
    return reverse("core:shortlink_list")


def _create_url():
    return reverse("core:shortlink_create")


def _edit_url(link):
    return reverse("core:shortlink_edit", kwargs={"pk": link.pk})


def _delete_url(link):
    return reverse("core:shortlink_delete", kwargs={"pk": link.pk})


def _redirect_url(code):
    return reverse("core:shortlink_redirect", kwargs={"code": code})


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_str_shows_name_and_public_path():
    link = ShortLinkFactory(name="Docs", code="docs")
    assert str(link) == "Docs (/s/docs/)"


@pytest.mark.sweep
def test_code_rejects_non_slug_characters():
    from django.core.exceptions import ValidationError

    link = ShortLink(name="Bad", code="not a slug!", target_url="https://example.test")
    with pytest.raises(ValidationError):
        link.full_clean()


# ---------------------------------------------------------------------------
# Permissions -- admin views
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_list_anon_redirected_to_login(client):
    resp = client.get(_list_url())
    assert resp.status_code == 302
    assert reverse("accounts:login") in resp["Location"]


@pytest.mark.sweep
def test_list_non_superuser_forbidden(client):
    client.force_login(UserFactory())
    resp = client.get(_list_url())
    assert resp.status_code == 403


@pytest.mark.sweep
def test_create_anon_redirected_to_login(client):
    resp = client.get(_create_url())
    assert resp.status_code == 302


@pytest.mark.sweep
def test_edit_non_superuser_forbidden(client):
    link = ShortLinkFactory()
    client.force_login(UserFactory())
    resp = client.get(_edit_url(link))
    assert resp.status_code == 403


def test_list_superuser_ok_and_shows_links(client):
    ShortLinkFactory(name="My Docs")
    client.force_login(_superuser())
    resp = client.get(_list_url())
    assert resp.status_code == 200
    assert b"My Docs" in resp.content


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_superuser_creates_link_with_creator(client):
    admin = _superuser()
    client.force_login(admin)
    resp = client.post(
        _create_url(),
        {"name": "Rules PDF", "code": "rules", "target_url": "https://example.test/rules.pdf"},
    )
    assert resp.status_code == 302
    link = ShortLink.objects.get(code="rules")
    assert link.name == "Rules PDF"
    assert link.created_by == admin


@pytest.mark.sweep
def test_create_duplicate_code_rejected_with_form_error_not_500(client):
    ShortLinkFactory(code="dup")
    client.force_login(_superuser())
    resp = client.post(
        _create_url(),
        {"name": "Second", "code": "dup", "target_url": "https://example.test/second"},
    )
    assert resp.status_code == 400
    assert "code" in resp.context["form"].errors
    assert ShortLink.objects.filter(code="dup").count() == 1


@pytest.mark.sweep
def test_create_invalid_code_rejected_with_form_error(client):
    client.force_login(_superuser())
    resp = client.post(
        _create_url(),
        {"name": "Bad", "code": "not a slug!", "target_url": "https://example.test"},
    )
    assert resp.status_code == 400
    assert "code" in resp.context["form"].errors
    assert not ShortLink.objects.filter(name="Bad").exists()


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_edit_get_prefills_form(client):
    link = ShortLinkFactory(name="Old Name")
    client.force_login(_superuser())
    resp = client.get(_edit_url(link))
    assert resp.status_code == 200
    assert b"Old Name" in resp.content


def test_edit_post_updates_fields(client):
    link = ShortLinkFactory(name="Old Name", code="stable-code")
    client.force_login(_superuser())
    resp = client.post(
        _edit_url(link),
        {"name": "New Name", "code": "stable-code", "target_url": "https://example.test/new"},
    )
    assert resp.status_code == 302
    link.refresh_from_db()
    assert link.name == "New Name"
    assert link.target_url == "https://example.test/new"


@pytest.mark.sweep
def test_edit_post_duplicate_code_rejected(client):
    ShortLinkFactory(code="taken")
    other = ShortLinkFactory(code="mine")
    client.force_login(_superuser())
    resp = client.post(
        _edit_url(other),
        {"name": other.name, "code": "taken", "target_url": other.target_url},
    )
    assert resp.status_code == 400
    assert "code" in resp.context["form"].errors
    other.refresh_from_db()
    assert other.code == "mine"


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_superuser_removes_row(client):
    link = ShortLinkFactory()
    client.force_login(_superuser())
    resp = client.post(_delete_url(link))
    assert resp.status_code == 302
    assert not ShortLink.objects.filter(pk=link.pk).exists()


@pytest.mark.sweep
def test_delete_get_not_allowed(client):
    link = ShortLinkFactory()
    client.force_login(_superuser())
    resp = client.get(_delete_url(link))
    assert resp.status_code == 405


# ---------------------------------------------------------------------------
# Public redirect
# ---------------------------------------------------------------------------


def test_redirect_no_auth_required(client):
    ShortLinkFactory(code="go", target_url="https://example.test/dest")
    resp = client.get(_redirect_url("go"))
    assert resp.status_code == 302
    assert resp["Location"] == "https://example.test/dest"


@pytest.mark.sweep
def test_redirect_increments_click_count(client):
    link = ShortLinkFactory(code="ctr")
    client.get(_redirect_url("ctr"))
    client.get(_redirect_url("ctr"))
    link.refresh_from_db()
    assert link.click_count == 2


# ---------------------------------------------------------------------------
# Copy button and QR download
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_list_has_copy_button_with_absolute_short_url(client):
    link = ShortLinkFactory(code="docs")
    client.force_login(_superuser())
    html = client.get(_list_url()).content.decode()
    assert f'data-copy-text="http://testserver/s/{link.code}/"' in html


@pytest.mark.parametrize(
    ("fmt", "content_type", "magic"),
    [("png", "image/png", b"\x89PNG"), ("svg", "image/svg+xml", b"<?xml")],
)
def test_qr_download(client, fmt, content_type, magic):
    link = ShortLinkFactory(code="docs")
    client.force_login(_superuser())
    resp = client.get(reverse("core:shortlink_qr", kwargs={"pk": link.pk, "fmt": fmt}))
    assert resp["Content-Type"] == content_type
    assert resp["Content-Disposition"] == f'attachment; filename="short-link-docs.{fmt}"'
    assert resp.content.startswith(magic)


def test_qr_unknown_format_404_and_non_superuser_forbidden(client):
    link = ShortLinkFactory()
    url = reverse("core:shortlink_qr", kwargs={"pk": link.pk, "fmt": "gif"})
    client.force_login(UserFactory())
    assert client.get(url).status_code == 403
    client.force_login(_superuser())
    assert client.get(url).status_code == 404
