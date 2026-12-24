"""League and stage reorder endpoints: POST {"ordered_ids": [...]} -> 204 or 400."""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _setup(kind, tournament, orders=(1, 2, 3), abbrev="IR"):
    """Return (url, rows, foreign_row): rows under one parent, foreign under a sibling parent."""
    if kind == "league":
        rows = [LeagueFactory(tournament=tournament, order=order) for order in orders]
        url = reverse("tournament:league_reorder", kwargs={"slug": tournament.slug})
        return url, rows, LeagueFactory()
    league = LeagueFactory(tournament=tournament, abbrev=abbrev)
    rows = [StageFactory(league=league, order=order) for order in orders]
    url = reverse("tournament:stage_reorder", kwargs={"slug": tournament.slug, "abbrev": abbrev})
    foreign = StageFactory(league=LeagueFactory(tournament=tournament, abbrev=f"V{abbrev}"))
    return url, rows, foreign


def _post(client, url, body):
    data = body if isinstance(body, str) else json.dumps(body)
    return client.post(url, data=data, content_type="application/json")


def _orders(rows):
    for row in rows:
        row.refresh_from_db()
    return [row.order for row in rows]


@pytest.mark.parametrize("kind", ["league", "stage"])
def test_reorder_assigns_ranks_in_submitted_order_and_refuses_bad_bodies(
    host_client, tournament, kind
):
    """Access is declared in the access matrix; this is the endpoint's own contract."""
    url, rows, foreign = _setup(kind, tournament)
    # The league endpoint shares the stage one's body handling: one reorder and the foreign id.
    for permutation in [(2, 1, 0), (0, 1, 2)][: 1 if kind == "league" else 2]:
        ordered = [rows[i] for i in permutation]
        response = _post(host_client, url, {"ordered_ids": [row.pk for row in ordered]})
        assert response.status_code == 204, permutation
        assert _orders(ordered) == [1, 2, 3], permutation

    for body, error in [
        ("not json", "invalid_json"),
        ({"foo": "bar"}, "malformed_body"),
        ([], "malformed_body"),
        ({"ordered_ids": ["a", "b"]}, "malformed_body"),
    ][: 1 if kind == "league" else 4]:
        response = _post(host_client, url, body)
        assert response.status_code == 400, body
        assert response.json()["error"] == error, body

    before = _orders(rows)
    response = _post(host_client, url, {"ordered_ids": [rows[0].pk, rows[0].pk, rows[1].pk]})
    assert response.json()["error"] == "duplicate_ids"
    assert _orders(rows) == before  # rejected before any write

    response = _post(host_client, url, {"ordered_ids": [rows[0].pk, rows[1].pk, foreign.pk]})
    assert response.status_code == 400
    assert response.json() == {
        "error": "id_set_mismatch",
        "detail": {"missing": [rows[2].pk], "extra": [foreign.pk]},
    }


def test_a_stage_with_matches_keeps_its_place(host_client, tournament):
    """Its codes carry its position (#710): moving it would let another stage repeat them."""
    cases = [
        ((1, 2, 3), (1, 0, 2), 400),  # the stage with matches would become first
        ((1, 2, 3), (2, 1, 0), 204),  # it stays second; the stages without matches swap
        # A deleted stage left a gap: the others swap around the stage with matches,
        # which keeps its 3 instead of being renumbered to 2.
        ((1, 3, 4), (2, 1, 0), 204),
    ]
    for n, (orders, permutation, status) in enumerate(cases):
        url, rows, _ = _setup("stage", tournament, orders=orders, abbrev=f"I{n}")
        MatchFactory(stage=rows[1], sequence=1)
        ordered = [rows[i] for i in permutation]
        response = _post(host_client, url, {"ordered_ids": [row.pk for row in ordered]})
        assert response.status_code == status, orders
        if status == 400:
            assert response.json() == {
                "error": "stage_has_matches",
                "detail": {"stages": [rows[1].name]},
            }
            assert _orders(rows) == list(orders)
            assert len(list(get_messages(response.wsgi_request))) == 1
        else:
            assert _orders(ordered) == list(orders)

    # a league of another tournament is a 404
    LeagueFactory(abbrev="XT")
    url = reverse("tournament:stage_reorder", kwargs={"slug": tournament.slug, "abbrev": "XT"})
    assert _post(host_client, url, {"ordered_ids": []}).status_code == 404
