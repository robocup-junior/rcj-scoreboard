"""S0 of the referee planner (#382): the plan page offers the planner, or says why it cannot."""

import builtins
import importlib.util

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

OFFERED = "The planner proposes referees for matches that already have a time."
UNAVAILABLE = "The referee planner is not available."


def _missing_ortools(monkeypatch):
    """An install without the optional OR-Tools package."""
    real_import, real_find_spec = builtins.__import__, importlib.util.find_spec

    def failing_import(name, *args, **kwargs):
        if name.startswith("ortools"):
            raise ImportError("No module named 'ortools'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing_import)
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: None if name.startswith("ortools") else real_find_spec(name, *a, **k),
    )


def _switched_off(monkeypatch, settings):
    settings.REFEREE_SOLVER_ENABLED = False


@pytest.mark.parametrize(
    "setup, reason",
    [
        (None, None),
        (_switched_off, "switched off"),
        (_missing_ortools, "No module named &#x27;ortools&#x27;"),
    ],
)
def test_the_plan_page_offers_the_planner_or_says_why_not(
    host_client, tournament, monkeypatch, settings, setup, reason
):
    if setup is _switched_off:
        setup(monkeypatch, settings)
    elif setup:
        setup(monkeypatch)
    response = host_client.get(reverse("soccer:referee_plan", kwargs={"slug": tournament.slug}))
    html = response.content.decode()
    assert response.status_code == 200
    if reason is None:
        assert OFFERED in html and UNAVAILABLE not in html
    else:
        assert UNAVAILABLE in html and reason in html
        assert OFFERED not in html
