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
