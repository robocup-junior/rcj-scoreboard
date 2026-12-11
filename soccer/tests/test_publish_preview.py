"""The publish previews show matches as the public will see them once published (PB-018): the
calendar's publish pop-up and the stage publish table read the public labels, so a match that
hides its placeholders reads "Opponent to be decided" there too."""

import datetime as dt

import pytest
from django.urls import reverse

from soccer.tests import test_publish_changes as _base

world = _base.world  # the fixture of the publish tests
publish, resave = _base.publish, _base.resave

pytestmark = pytest.mark.django_db


def _open_slot(w, seq=1, *, hide):
    return w.match(
        seq,
        home_team=w.mine,
        away_team=None,
        away_placeholder="Winner of SO#0:SF1",
        hide_placeholders=hide,
    )


def _popup(client, w, *matches):
    u = reverse("tournament:calendar_publish_preview", kwargs={"slug": w.t.slug})
    r = client.get(u, {"matches": ",".join(str(m.pk) for m in matches)})
    assert r.status_code == 200
    return {i["id"]: i for i in r.json()["items"]}


def _table(client, w):
    u = reverse("soccer:stage_publish", kwargs={"slug": w.t.slug, "abbrev": "SO", "pk": w.stage.pk})
    r = client.get(u)
    assert r.status_code == 200
    return r.content.decode()


def test_the_popup_names_a_hidden_slot_as_the_public_will_see_it(host_client, world):
    hidden = _open_slot(world, 1, hide=True)
    shown = _open_slot(world, 2, hide=False)
    items = _popup(host_client, world, hidden, shown)
    assert items[hidden.pk]["public"] == "Mine vs Opponent to be decided"
    assert items[shown.pk]["public"] == "Mine vs Winner SF1"


def test_the_popup_shows_the_version_being_published_not_the_published_one(host_client, world):
    m = _open_slot(world, hide=False)
    publish(world, m)
    resave(m, hide_placeholders=True)
    assert _popup(host_client, world, m)[m.pk]["public"] == "Mine vs Opponent to be decided"


def test_the_table_says_what_the_public_sees_for_a_hidden_slot(host_client, world):
    _open_slot(world, 1, hide=True)
    body = _table(host_client, world)
    assert "Once published, teams and the public see Mine vs Opponent to be decided" in body


def test_the_table_adds_nothing_when_the_public_sees_the_same_matchup(host_client, world):
    _open_slot(world, 1, hide=False)
    world.match(2, home_team=world.mine, away_team=world.rival, hide_placeholders=True)
    assert "data-public-matchup" not in _table(host_client, world)


def test_teams_see_reads_the_published_hidden_slot_as_the_public_does(host_client, world):
    m = _open_slot(world, hide=True)
    publish(world, m)
    resave(m, scheduled_start=m.scheduled_start + dt.timedelta(hours=1))
    body = _table(host_client, world)
    assert "Mine vs Opponent to be decided." in body
    assert "Mine vs Winner SF1." not in body


def test_the_no_javascript_publish_page_names_a_hidden_slot_as_the_public_will_see_it(
    host_client, world
):
    m = _open_slot(world, hide=True)
    u = reverse("tournament:team_event_publish", kwargs={"slug": world.t.slug})
    body = host_client.get(u, {"plain": "1", "items": f"match:{m.pk}"}).content.decode()
    assert "Mine vs Opponent to be decided" in body
    assert "Winner SF1" not in body
