"""Tests for League + Stage reorder endpoints (issue #11).

Endpoints accept JSON body {"ordered_ids": [int, ...]} and respond
204 on success or 400 with a documented error shape on validation
failure. Reindex is done inside transaction.atomic() using a
two-pass pk-offset-sentinel / final-rank algorithm compatible with
both SQLite and PostgreSQL (no deferrable unique constraints).
"""

import json
from unittest.mock import patch

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _host_client(client, tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=tournament,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    return client


# ---------------------------------------------------------------------------
# LeagueReorderView — auth
# ---------------------------------------------------------------------------


def test_league_reorder_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 302


def test_league_reorder_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# LeagueReorderView — happy paths
# ---------------------------------------------------------------------------


def test_league_reorder_full_reverse(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    l3 = LeagueFactory(tournament=t, order=3)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l3.pk, l2.pk, l1.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    l1.refresh_from_db()
    l2.refresh_from_db()
    l3.refresh_from_db()
    assert l3.order == 1
    assert l2.order == 2
    assert l1.order == 3


def test_league_reorder_noop_idempotent(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l1.pk, l2.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    l1.refresh_from_db()
    l2.refresh_from_db()
    assert l1.order == 1
    assert l2.order == 2


# ---------------------------------------------------------------------------
# LeagueReorderView — validation
# ---------------------------------------------------------------------------


def test_league_reorder_rejects_invalid_json(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(url, data="not json", content_type="application/json")
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_json"


def test_league_reorder_rejects_missing_ordered_ids_key(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"foo": "bar"}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "malformed_body"


def test_league_reorder_rejects_non_int_list_elements(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": ["a", "b"]}),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert response.json()["error"] == "malformed_body"


def test_league_reorder_rejects_missing_ids(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    l3 = LeagueFactory(tournament=t, order=3)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l1.pk, l2.pk]}),  # l3 missing
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "id_set_mismatch"
    assert l3.pk in body["detail"]["missing"]


def test_league_reorder_rejects_extra_ids_from_other_tournament(client):
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    other_league = LeagueFactory()  # different tournament
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l1.pk, other_league.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "id_set_mismatch"
    assert other_league.pk in body["detail"]["extra"]


# ---------------------------------------------------------------------------
# LeagueReorderView — atomicity
# ---------------------------------------------------------------------------


def test_league_reorder_atomicity_rolls_back_on_pass2_failure(client):
    """If pass 2 fails mid-reindex, pass 1's sentinel changes must
    roll back. Verified by patching the internal helper to apply
    pass 1 then raise, and asserting orders are unchanged."""
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    l3 = LeagueFactory(tournament=t, order=3)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})

    original_orders = {lg.pk: lg.order for lg in [l1, l2, l3]}

    def raise_after_pass_1(queryset, ordered_ids):
        for pk in ordered_ids:
            queryset.filter(pk=pk).update(order=pk + 1_000_000)
        raise RuntimeError("simulated pass-2 failure")

    with (
        patch(
            "core.league_views._reindex_order_inner",
            side_effect=raise_after_pass_1,
        ),
        pytest.raises(RuntimeError),
    ):
        client.post(
            url,
            data=json.dumps({"ordered_ids": [l3.pk, l2.pk, l1.pk]}),
            content_type="application/json",
        )

    for league in [l1, l2, l3]:
        league.refresh_from_db()
        assert league.order == original_orders[league.pk]


# ---------------------------------------------------------------------------
# StageReorderView
# ---------------------------------------------------------------------------


def test_stage_reorder_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 302


def test_stage_reorder_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 403


def test_stage_reorder_full_reverse(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    s1 = StageFactory(league=league, order=1)
    s2 = StageFactory(league=league, order=2)
    s3 = StageFactory(league=league, order=3)
    client = _host_client(client, t)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [s3.pk, s2.pk, s1.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    s1.refresh_from_db()
    s2.refresh_from_db()
    s3.refresh_from_db()
    assert s3.order == 1
    assert s2.order == 2
    assert s1.order == 3


def test_stage_reorder_rejects_ids_from_other_league(client):
    t = TournamentFactory(is_public=False)
    league_ir = LeagueFactory(tournament=t, abbrev="IR")
    league_vis = LeagueFactory(tournament=t, abbrev="VIS")
    s1 = StageFactory(league=league_ir, order=1)
    s_foreign = StageFactory(league=league_vis, order=1)
    client = _host_client(client, t)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [s1.pk, s_foreign.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "id_set_mismatch"
    assert s_foreign.pk in body["detail"]["extra"]


def test_stage_reorder_cross_tournament_abbrev_404s(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(abbrev="IR")  # different tournament
    client = _host_client(client, t)
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": []}),
        content_type="application/json",
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# _reindex_order_inner — dynamic sentinel base (regression for review feedback)
# ---------------------------------------------------------------------------


def test_reindex_handles_existing_high_order_values_without_collision(client):
    """Before R1d, pass 1 offset was a hard-coded pk + 1_000_000, which
    collided with legacy rows that already had order > 1_000_000. The
    fix computes a dynamic base from the current max + N + 1, so any
    pre-existing value is strictly below the sentinel range. This test
    seeds a row with a large order (simulating a repaired/imported row)
    and proves the reorder still completes cleanly."""
    t = TournamentFactory(is_public=False)
    l1 = LeagueFactory(tournament=t, order=1)
    l2 = LeagueFactory(tournament=t, order=2)
    # Simulate a legacy row manually nudged into the old sentinel range.
    l_big = LeagueFactory(tournament=t, order=2_000_000)
    client = _host_client(client, t)
    url = reverse("tournament:league_reorder", kwargs={"slug": t.slug})
    response = client.post(
        url,
        data=json.dumps({"ordered_ids": [l_big.pk, l1.pk, l2.pk]}),
        content_type="application/json",
    )
    assert response.status_code == 204
    l_big.refresh_from_db()
    l1.refresh_from_db()
    l2.refresh_from_db()
    assert (l_big.order, l1.order, l2.order) == (1, 2, 3)
