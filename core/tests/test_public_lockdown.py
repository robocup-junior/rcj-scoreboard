"""The public (visitors, accounts with no role or link) opens only the public keep-list of a
public tournament; everything else there is a 404 (user decision 2026-11-19)."""

import pytest
from django.urls import reverse

from core.tests.access_matrix_helpers import build_world, new_client
from rescue.constants import RESCUE_STAGE_TYPE_LINE

pytestmark = pytest.mark.django_db


def _urls(world):
    slug = world.tournament.slug
    so, rl = world.league["soccer"].abbrev, world.league["rescue"].abbrev
    soccer_stage = world.stage["soccer"].pk
    line = world.stage[RESCUE_STAGE_TYPE_LINE].pk
    keep = [
        reverse("tournament:dashboard", kwargs={"slug": slug}),
        reverse("tournament:league_detail", kwargs={"slug": slug, "abbrev": so}),
        reverse("soccer:landing", kwargs={"slug": slug}),
        reverse("rescue:landing", kwargs={"slug": slug}),
        reverse("soccer:schedule", kwargs={"slug": slug}),
        reverse(
            "tournament:team_schedule",
            kwargs={"slug": slug, "abbrev": so, "team_pk": world.team["soccer"].pk},
        ),
        reverse("soccer:league_standings", kwargs={"slug": slug, "abbrev": so}),
    ]
    closed = [
        reverse("soccer:stage_standings", kwargs={"slug": slug, "abbrev": so, "pk": soccer_stage}),
        reverse("tournament:entry_list", kwargs={"slug": slug, "abbrev": so, "pk": soccer_stage}),
        reverse("rescue:stage", kwargs={"slug": slug, "abbrev": rl, "pk": line}),
        reverse("tournament:team_list", kwargs={"slug": slug, "abbrev": so}),
        reverse("tournament:referee_detail", kwargs={"slug": slug, "pk": world.referee.pk}),
    ]
    return keep, closed


def test_the_public_opens_only_the_keep_list_and_a_linked_referee_keeps_their_pages(
    settings, tmp_path
):
    """One world (the slow part) for the anonymous visitor, a viewer and a linked referee."""
    settings.MEDIA_ROOT = tmp_path
    world = build_world(True)
    keep, closed = _urls(world)
    for kind in ("anon", "viewer"):
        client = new_client(kind, world)
        assert {url: client.get(url).status_code for url in keep} == dict.fromkeys(keep, 200), kind
        if kind == "anon":
            # Signed out: closed pages send the visitor to sign in.
            for url in closed:
                response = client.get(url)
                assert (response.status_code, response["Location"]) == (
                    302,
                    f"/accounts/login/?next={url}",
                ), url
        else:
            assert {url: client.get(url).status_code for url in closed} == dict.fromkeys(
                closed, 404
            )

    client = new_client("assigned_referee", world)
    assert {url: client.get(url).status_code for url in closed} == dict.fromkeys(closed, 200)
    match = reverse(
        "soccer:match_edit", kwargs={"slug": world.tournament.slug, "number": world.match.number}
    )
    assert client.get(match).status_code == 200
