"""Regression tests for the step 8 review findings (V8-*), over the publishing test world."""

import re

import pytest
from django.urls import reverse

from core.notifications.items import soccer_team_items
from soccer import publishing
from soccer.models import Match
from soccer.published import CHANGED, PUBLISHED
from soccer.tests.test_publish_changes import (  # noqa: F401  (fixtures)
    _fresh_cache,
    at,
    publish,
    resave,
    world,
)

pytestmark = pytest.mark.django_db


def publish_url(w):
    return reverse(
        "soccer:stage_publish", kwargs={"slug": w.t.slug, "abbrev": "SO", "pk": w.stage.pk}
    )


def test_v8_2_a_cancelled_published_match_can_be_published_from_the_table(world, host_client):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    internal_cancelled = world.match(2, home_team=world.mine, away_team=world.third)
    publish(world, m)
    resave(m, status=Match.Status.CANCELLED)
    resave(internal_cancelled, status=Match.Status.CANCELLED)
    html = host_client.get(publish_url(world)).content.decode()
    assert f'name="matches" value="{m.pk}"' in html
    # An internal cancelled match still has nothing to publish.
    assert f'name="matches" value="{internal_cancelled.pk}"' not in html
    host_client.post(
        publish_url(world), {"action": "selected", "verb": "publish", "matches": [m.pk]}
    )
    m.refresh_from_db()
    assert m.publish_state == PUBLISHED and m.published_snapshot["cancelled"] is True


def test_v8_2_a_cancelled_published_match_can_be_republished_and_made_internal(world):
    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, status=Match.Status.CANCELLED)
    result = publishing.set_visibility(world.t, [m.pk], publishing.REPUBLISH)
    assert result.changed == 1 and not result.skipped
    m.refresh_from_db()
    assert m.published_snapshot["cancelled"] is True
    assert publishing.set_visibility(world.t, [m.pk], publishing.UNPUBLISH).changed == 1


def test_v8_3_a_cancel_reaches_the_display_and_up_next_only_when_published(world):
    from django.test import Client

    from soccer.views.display import upcoming_matches

    m = world.match(1, home_team=world.mine, away_team=world.rival)
    publish(world, m)
    resave(m, status=Match.Status.CANCELLED)
    league_page = reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    assert [x.pk for x in upcoming_matches(world.t)] == [m.pk]
    assert [x.pk for x in Client().get(league_page).context["upcoming_matches"]] == [m.pk]
    publishing.publish_changes(world.t)
    assert upcoming_matches(world.t) == []
    assert Client().get(league_page).context["upcoming_matches"] == []


def test_v8_4_hiding_placeholders_is_limited_to_the_stage_of_the_publish_page(world, host_client):
    from core.tests.factories import StageFactory

    mine = world.match(1, home_team=world.mine, away_team=None, away_placeholder="Winner of SF1")
    other_stage = StageFactory(league=world.league, name="Other", order=900)
    elsewhere = Match.objects.get(pk=world.match(2).pk)
    elsewhere.stage = other_stage
    elsewhere.save()
    host_client.post(
        publish_url(world),
        {"action": "hide_placeholders", "matches": [mine.pk, elsewhere.pk]},
    )
    mine.refresh_from_db()
    elsewhere.refresh_from_db()
    assert mine.hide_placeholders is True
    assert elsewhere.hide_placeholders is False


def test_v8_5_the_opponent_fingerprint_keeps_the_raw_placeholder_text(world):
    """A team's last known state from before this step has the raw placeholder; changing it to
    the humanized text would read as "opponent changed" for every open slot at deploy."""
    from core.notifications.items import display_opponent

    m = world.match(1, home_team=world.mine, away_team=None, away_placeholder="Winner of SO#0:SF1")
    publish(world, m)
    item = next(i for i in soccer_team_items(world.t) if i.scope == ("team", world.mine.pk))
    assert item.fp["opponent"] == "Winner of SO#0:SF1" and item.fp["opponent_known"] is False
    assert item.title == "Soccer match against Winner SF1"
    assert display_opponent("Winner of SO#0:SF1", False) == "Winner SF1"
    assert display_opponent("Rival", True) == "Rival"
