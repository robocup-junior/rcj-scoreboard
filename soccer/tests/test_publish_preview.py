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
    r = client.get(u, {"items": ",".join(f"match:{m.pk}" for m in matches)})
    assert r.status_code == 200
    return {i["id"]: i for i in r.json()["items"]}


def _table(client, w):
    u = reverse("soccer:stage_publish", kwargs={"slug": w.t.slug, "abbrev": "SO", "pk": w.stage.pk})
    r = client.get(u)
    assert r.status_code == 200
    return r.content.decode()


def test_the_previews_name_a_hidden_slot_as_the_public_will_see_it(host_client, world):
    shown = _open_slot(world, 1, hide=False)
    world.match(2, home_team=world.mine, away_team=world.rival, hide_placeholders=True)
    # The table adds nothing when the public sees the same matchup.
    assert "data-public-matchup" not in _table(host_client, world)

    hidden = _open_slot(world, 3, hide=True)
    body = _table(host_client, world)
    assert "Once published, teams and the public see Mine vs Opponent to be decided" in body
    items = _popup(host_client, world, hidden, shown)
    assert items[hidden.pk]["public"] == "Mine vs Opponent to be decided"
    assert items[shown.pk]["public"] == "Mine vs Winner SF1"
    # The no-JavaScript publish page says the same.
    u = reverse("tournament:team_event_publish", kwargs={"slug": world.t.slug})
    plain = host_client.get(u, {"plain": "1", "items": f"match:{hidden.pk}"}).content.decode()
    assert "Mine vs Opponent to be decided" in plain and "Winner SF1" not in plain

    # "Teams see" reads the published hidden slot as the public does.
    publish(world, hidden)
    resave(hidden, scheduled_start=hidden.scheduled_start + dt.timedelta(hours=1))
    body = _table(host_client, world)
    assert "Mine vs Opponent to be decided." in body
    assert "Mine vs Winner SF1." not in body

    # The pop-up shows the version being published, not the published one.
    publish(world, shown)
    resave(shown, hide_placeholders=True)
    assert _popup(host_client, world, shown)[shown.pk]["public"] == "Mine vs Opponent to be decided"
