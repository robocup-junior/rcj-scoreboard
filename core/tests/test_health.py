"""Tests for the /healthz/ container probe."""

import pytest

pytestmark = pytest.mark.django_db


def test_healthz_ok(client):
    resp = client.get("/healthz/")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_healthz_requires_no_auth(client):
    # Anonymous GET must be a plain 200 — a login redirect would make
    # the orchestrator mark a healthy container unhealthy.
    resp = client.get("/healthz/", follow=False)
    assert resp.status_code == 200


def test_healthz_db_failure_returns_503(client, monkeypatch):
    from django.db import connection

    def _boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(connection, "cursor", _boom)
    resp = client.get("/healthz/")
    assert resp.status_code == 503
    assert resp.json()["status"] == "unhealthy"


def test_healthz_answers_disallowed_host(client):
    """The container probe sends Host: 127.0.0.1, which production
    ALLOWED_HOSTS excludes. The HealthCheckMiddleware must answer
    before host validation — verified against a host the test
    settings do not allow."""
    resp = client.get("/healthz/", HTTP_HOST="not-in-allowed-hosts.invalid")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
