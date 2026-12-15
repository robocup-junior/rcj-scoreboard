"""League and stage reorder endpoints: POST {"ordered_ids": [...]} -> 204 or 400."""

import json

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

KINDS = pytest.mark.parametrize("kind", ["league", "stage"])


def _setup(kind, tournament, orders=(1, 2, 3)):
    """Return (url, rows, foreign_row): rows under one parent, foreign under a sibling parent."""
    if kind == "league":
        rows = [LeagueFactory(tournament=tournament, order=order) for order in orders]
        url = reverse("tournament:league_reorder", kwargs={"slug": tournament.slug})
        return url, rows, LeagueFactory()
    league = LeagueFactory(tournament=tournament, abbrev="IR")
    rows = [StageFactory(league=league, order=order) for order in orders]
    url = reverse("tournament:stage_reorder", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    foreign = StageFactory(league=LeagueFactory(tournament=tournament, abbrev="VIS"))
    return url, rows, foreign


def _post(client, url, body):
    data = body if isinstance(body, str) else json.dumps(body)
    return client.post(url, data=data, content_type="application/json")


def _orders(rows):
    for row in rows:
        row.refresh_from_db()
    return [row.order for row in rows]


@KINDS
def test_access(client_for, public_tournament, kind):
    url, _, _ = _setup(kind, public_tournament)
    assert_access(client_for, url, method="post", anon="login", viewer=403, referee=403)


@KINDS
@pytest.mark.parametrize("permutation", [(2, 1, 0), (0, 1, 2)])
def test_reorder_assigns_ranks_in_submitted_order(host_client, tournament, kind, permutation):
    url, rows, _ = _setup(kind, tournament)
    ordered = [rows[i] for i in permutation]
    assert _post(host_client, url, {"ordered_ids": [row.pk for row in ordered]}).status_code == 204
    assert _orders(ordered) == [1, 2, 3]


@KINDS
@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("not json", "invalid_json"),
        ({"foo": "bar"}, "malformed_body"),
        ({"ordered_ids": ["a", "b"]}, "malformed_body"),
    ],
)
def test_malformed_body_is_400(host_client, tournament, kind, body, error):
    url, _, _ = _setup(kind, tournament)
    response = _post(host_client, url, body)
    assert response.status_code == 400
    assert response.json()["error"] == error


@KINDS
def test_duplicate_ids_are_rejected_before_any_write(host_client, tournament, kind):
    url, rows, _ = _setup(kind, tournament, orders=(1, 2))
    response = _post(host_client, url, {"ordered_ids": [rows[0].pk, rows[0].pk, rows[1].pk]})
    assert response.json()["error"] == "duplicate_ids"
    assert _orders(rows) == [1, 2]


@KINDS
def test_id_set_mismatch_reports_missing_and_extra(host_client, tournament, kind):
    url, rows, foreign = _setup(kind, tournament)
    response = _post(host_client, url, {"ordered_ids": [rows[0].pk, rows[1].pk, foreign.pk]})
    assert response.status_code == 400
    assert response.json() == {
        "error": "id_set_mismatch",
        "detail": {"missing": [rows[2].pk], "extra": [foreign.pk]},
    }


@pytest.mark.parametrize(
    ("orders", "permutation", "status"),
    [
        ((1, 2, 3), (1, 0, 2), 400),  # the stage with matches would become first
        ((1, 2, 3), (2, 1, 0), 204),  # it stays second; the stages without matches swap
        # A deleted stage left a gap: the others swap around the stage with matches,
        # which keeps its 3 instead of being renumbered to 2.
        ((1, 3, 4), (2, 1, 0), 204),
    ],
)
def test_a_stage_with_matches_keeps_its_place(host_client, tournament, orders, permutation, status):
    """Its codes carry its position (#710): moving it would let another stage repeat them."""
    url, rows, _ = _setup("stage", tournament, orders=orders)
    MatchFactory(stage=rows[1], sequence=1)
    ordered = [rows[i] for i in permutation]
    response = _post(host_client, url, {"ordered_ids": [row.pk for row in ordered]})
    assert response.status_code == status
    if status == 400:
        assert response.json() == {
            "error": "stage_has_matches",
            "detail": {"stages": [rows[1].name]},
        }
        assert _orders(rows) == list(orders)
        assert len(list(get_messages(response.wsgi_request))) == 1
    else:
        assert _orders(ordered) == list(orders)


def test_stage_reorder_404s_for_a_league_of_another_tournament(host_client, tournament):
    LeagueFactory(abbrev="IR")
    url = reverse("tournament:stage_reorder", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert _post(host_client, url, {"ordered_ids": []}).status_code == 404
