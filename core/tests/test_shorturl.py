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


def _create_url():
    return reverse("core:shortlink_create")


def _delete_url(link):
    return reverse("core:shortlink_delete", kwargs={"pk": link.pk})


def _redirect_url(code):
    return reverse("core:shortlink_redirect", kwargs={"code": code})


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_code_rejects_non_slug_characters():
    from django.core.exceptions import ValidationError

    link = ShortLink(name="Bad", code="not a slug!", target_url="https://example.test")
    with pytest.raises(ValidationError) as refused:
        link.full_clean()
    assert "code" in refused.value.message_dict


# ---------------------------------------------------------------------------
# Permissions -- admin views
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_superuser_removes_row(client):
    link = ShortLinkFactory()
    client.force_login(_superuser())
    resp = client.post(_delete_url(link))
    assert resp.status_code == 302
    assert not ShortLink.objects.filter(pk=link.pk).exists()


# ---------------------------------------------------------------------------
# Public redirect
# ---------------------------------------------------------------------------


def test_redirect_no_auth_required(client):
    ShortLinkFactory(code="go", target_url="https://example.test/dest")
    resp = client.get(_redirect_url("go"))
    assert resp.status_code == 302
    assert resp["Location"] == "https://example.test/dest"
