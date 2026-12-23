import pytest
from django.db import connection

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("host", ["testserver", "not-in-allowed-hosts.invalid"])
def test_healthz_is_anonymous_and_skips_host_validation(client, host):
    response = client.get("/healthz/", HTTP_HOST=host)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_db_failure_returns_503(client, monkeypatch):
    def broken_cursor(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(connection, "cursor", broken_cursor)
    response = client.get("/healthz/")
    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"


def test_staff_scrape_exposes_prometheus_metrics(client, user):
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    client.force_login(user)
    response = client.get("/metrics/")
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response["Content-Type"].startswith("text/plain")
    for name in (
        "django_http_requests_before_middlewares_total",
        "rcj_match_writes_total",
        "rcj_idempotency_replays_total",
        "rcj_autoplace_duration_seconds_count",
    ):
        assert f"\n{name} ".encode() in response.content


@pytest.mark.sweep
def test_metrics_token_scrapes_without_a_session(client, settings):
    settings.PROMETHEUS_METRICS_TOKEN = "test-scraper"
    response = client.get("/metrics/", HTTP_AUTHORIZATION="Bearer test-scraper")
    assert response.status_code == 200
    assert b"rcj_match_writes_total " in response.content
    assert "no-store" in response["Cache-Control"]
    assert client.post("/metrics/", HTTP_AUTHORIZATION="Bearer test-scraper").status_code == 405


@pytest.mark.parametrize(
    ("token", "authorization"),
    [
        ("", "Bearer "),
        ("", "Bearer test-scraper"),
        ("test-scraper", "Bearer wrong"),
        ("test-scraper", "Basic test-scraper"),
    ],
)
def test_metrics_rejects_invalid_credentials(client, settings, token, authorization):
    settings.PROMETHEUS_METRICS_TOKEN = token
    response = client.get("/metrics/", HTTP_AUTHORIZATION=authorization)
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == "Bearer"
