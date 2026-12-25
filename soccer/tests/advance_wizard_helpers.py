"""Helpers shared between tests, moved out of ``test_advance_wizard``."""

import re

from core.models import Team
from soccer.services.advance import advance_state
from tests.helpers import url


def _team(target, name):
    return Team.objects.get(league=target.league, name=name)


def _seeds(target):
    return {e.team.name: e.seed for e in target.entries.select_related("team")}


def _teams_step(client, target, *names, **extra):
    ids = [_team(target, n).pk for n in names]
    return client.post(
        url("soccer:advance_teams", target),
        {"selection": "1", "advance": ids, "confirm_replace": "1", **extra},
    )


def _advance(client, target, **data):
    """The one-click Advance with the teams as the page ticks them, unless ``advance`` is given."""
    if "advance" not in data:
        plan = advance_state(target).plan
        data["advance"] = plan.suggested_ids if plan else []
    return client.post(url("soccer:advance_confirm", target), data)


def _hidden(html):
    """The hidden fields of the Generate step's form, as a POST body."""
    body: dict[str, list[str]] = {}
    for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html):
        if name not in ("csrfmiddlewaretoken", "next"):
            body.setdefault(name, []).append(value)
    return body


def _walk(client, target, *, ticks=None):
    """Next on every step with nothing changed; returns the Generate response."""
    ticked = ticks or [
        t.name for t in Team.objects.filter(league=target.league).order_by("start_number")
    ]
    preview = client.get(url("soccer:advance_preview", target))
    assert preview.status_code == 200
    ids = re.findall(r'name="advance" value="(\d+)"[^>]*checked', preview.content.decode())
    if ticks is None:
        assert ids  # the qualifiers are pre-ticked
        resp = client.post(
            url("soccer:advance_teams", target),
            {"selection": "1", "advance": ids, "confirm_replace": "1"},
        )
    else:
        resp = _teams_step(client, target, *ticked)
    assert resp.status_code == 302 and resp.url == url("soccer:advance_seeding", target)
    seeding = client.get(resp.url)
    assert seeding.status_code == 200
    body = {
        m[0]: m[1] for m in re.findall(r'name="(seed-\d+)" value="(\d+)"', seeding.content.decode())
    }
    resp = client.post(url("soccer:advance_seeding", target), body)
    assert resp.status_code == 302 and resp.url == url("soccer:advance_pairings", target)
    pairings = client.get(resp.url)
    assert pairings.status_code == 200
    gen_url = url("soccer:advance_generate", target)
    generate = client.get(gen_url)
    assert generate.status_code == 200
    return client.post(gen_url, _hidden(generate.content.decode()))
