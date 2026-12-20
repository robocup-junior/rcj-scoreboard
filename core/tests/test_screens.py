"""Saved displays: the Displays pages, the screen a TV opens by its code and a visitor's Show."""

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import HiddenReadyDisplay, Screen, ScreenConfig, ScreenGroup, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory
from core.views import screens as screens_view

pytestmark = pytest.mark.django_db


def _config(t, name, league, seconds=15):
    config = ScreenConfig.objects.create(tournament=t, name=name, seconds=seconds)
    config.leagues.set([league])
    return config


def _at(monkeypatch, t, hour, minute, second):
    """Freeze the clock at that local time of the tournament's first day."""
    moment = datetime.datetime.combine(
        t.start_date, datetime.time(hour, minute, second), tzinfo=tournament_tz(t)
    )
    monkeypatch.setattr(timezone, "now", lambda: moment)


def _show(client, screen, **query):
    return client.get(
        reverse("tournament:saved_screen", args=[screen.tournament.slug, screen.code]), query
    )


def test_host_creates_edits_and_deletes_displays_tv_groups_and_tvs(
    host_client, public_tournament, league
):
    t = public_tournament
    url = lambda name, *args: reverse(f"tournament:{name}", args=[t.slug, *args])  # noqa: E731
    config_data = {
        "name": "Soccer hall",
        "leagues": [league.pk],
        "mode": "combined",
        "panels": ["results", "next"],
        "seconds": "20",
        "per_location": "2",
        "results_per_location": "1",
        "standings_top": "8",
        "now_mark": "on",
    }
    response = host_client.post(url("screen_config_create"), config_data)
    assert response.status_code == 302
    config = ScreenConfig.objects.get(tournament=t)
    assert (config.mode, config.panels, config.seconds, config.qr) == (
        "combined",
        ["next", "results"],
        20,
        False,
    )
    # The public tick is a form field, on for a new display.
    assert config.public is False
    new = host_client.get(url("screen_config_create")).context["form"]
    assert new["public"].value() is True
    assert list(config.leagues.all()) == [league]

    edit = host_client.get(url("screen_config_edit", config.pk))
    assert edit.status_code == 200
    assert "preview=1" in edit.context["preview_src"]
    assert f"leagues={league.abbrev}" in edit.context["preview_src"]
    # The preview script reads each ticked league's code off its box.
    assert f'data-abbrev="{league.abbrev}"' in edit.content.decode()
    host_client.post(url("screen_config_edit", config.pk), {**config_data, "name": "Hall A"})
    config.refresh_from_db()
    assert config.name == "Hall A"

    # A name is unique within the tournament.
    duplicate = host_client.post(url("screen_config_create"), {**config_data, "name": "hall a"})
    assert duplicate.status_code == 400
    # No league ticked is refused.
    none = host_client.post(url("screen_config_create"), {**config_data, "leagues": []})
    assert none.status_code == 400

    host_client.post(url("screen_group_create"), {"name": "Entrance", "configs": [config.pk]})
    group = ScreenGroup.objects.get(tournament=t)
    assert list(group.configs.all()) == [config]
    form = host_client.get(url("screen_create")).content.decode()
    assert "Hall A" in form and "Entrance" in form

    host_client.post(
        url("screen_create"),
        {
            "name": "Door TV",
            "size": "27",
            "orientation": "portrait",
            "shows": "group",
            "group": group.pk,
        },
    )
    screen = Screen.objects.get(tournament=t)
    assert len(screen.code) == 8 and screen.code.isalnum() and screen.code.islower()
    assert screen.shape().label == '27" portrait'
    assert list(screen.shown_configs()) == [config]

    page = host_client.get(url("screens"))
    assert page.status_code == 200
    assert reverse("tournament:saved_screen", args=[t.slug, screen.code]) in page.content.decode()
    # The screen shows up as a "Preview as" choice of its group's configuration.
    preview = host_client.get(url("screen_config_edit", config.pk)).context
    assert preview["preview_picked"] == f"27:portrait:{screen.code}"
    assert (preview["preview_picked"], 'Door TV (27" portrait)') in preview["preview_shapes"]

    host_client.post(url("screen_group_delete", group.pk))
    screen.refresh_from_db()
    assert screen.group is None and not ScreenGroup.objects.exists()
    host_client.post(url("screen_delete", screen.pk))
    host_client.post(url("screen_config_delete", config.pk))
    assert not Screen.objects.exists() and not ScreenConfig.objects.exists()


def test_a_member_without_a_committee_role_may_not_manage_screens(
    client_for, public_tournament, league
):
    t = public_tournament
    config = _config(t, "Hall", league)
    judge = client_for("rescue.judge")
    for name, args in (
        ("screens", []),
        ("screen_config_create", []),
        ("screen_config_edit", [config.pk]),
        ("screen_config_delete", [config.pk]),
    ):
        assert judge.get(reverse(f"tournament:{name}", args=[t.slug, *args])).status_code == 403
    response = judge.post(
        reverse("tournament:screen_group_create", args=[t.slug]), {"name": "Sneaky"}
    )
    assert response.status_code == 403
    assert not ScreenGroup.objects.exists()


def test_a_committee_manages_the_screens_of_its_own_leagues_only(client_for, tournament, league):
    t = tournament
    url = lambda name, *args: reverse(f"tournament:{name}", args=[t.slug, *args])  # noqa: E731
    rescue = LeagueFactory(tournament=t, league_type="rescue", abbrev="RL", name="Rescue Line")
    soccer_hall = _config(t, "Soccer hall", league)
    rescue_hall = _config(t, "Rescue hall", rescue)
    both = _config(t, "Both", league)
    both.leagues.add(rescue)
    rescue_wall = ScreenGroup.objects.create(tournament=t, name="Rescue wall")
    rescue_wall.configs.set([rescue_hall])
    soccer_tv = Screen.objects.create(tournament=t, name="Soccer TV")
    soccer_tv.configs.set([soccer_hall])
    wall_tv = Screen.objects.create(tournament=t, name="Wall TV", group=rescue_wall)
    committee = client_for("soccer.committee")

    page = committee.get(url("screens"))
    assert page.status_code == 200
    shown = {row.name for key in ("screens", "groups", "configs") for row in page.context[key]}
    assert shown == {"Soccer hall", "Soccer TV"}
    for name, pk in (
        ("screen_config_edit", rescue_hall.pk),
        ("screen_config_edit", both.pk),
        ("screen_config_delete", both.pk),
        ("screen_group_edit", rescue_wall.pk),
        ("screen_edit", wall_tv.pk),
        ("screen_delete", wall_tv.pk),
    ):
        assert committee.get(url(name, pk)).status_code == 404, name

    config_data = {
        "name": "Soccer foyer",
        "mode": "combined",
        "panels": ["next"],
        "seconds": "20",
        "per_location": "2",
        "results_per_location": "1",
        "standings_top": "8",
    }
    form = committee.get(url("screen_config_create")).context["form"]
    assert list(form.fields["leagues"].queryset) == [league]
    refused = committee.post(url("screen_config_create"), {**config_data, "leagues": [rescue.pk]})
    assert refused.status_code == 400 and "leagues" in refused.context["form"].errors
    added = committee.post(url("screen_config_create"), {**config_data, "leagues": [league.pk]})
    assert added.status_code == 302
    foyer = ScreenConfig.objects.get(name="Soccer foyer")

    # A screen picks from the committee's configurations and groups only.
    screen_data = {"name": "Soccer TV", "size": "42", "orientation": "landscape"}
    for picked in (
        {"shows": "own", "configs": [rescue_hall.pk]},
        {"shows": "group", "group": rescue_wall.pk},
    ):
        refused = committee.post(url("screen_edit", soccer_tv.pk), {**screen_data, **picked})
        assert refused.status_code == 400, picked
    saved = committee.post(
        url("screen_edit", soccer_tv.pk), {**screen_data, "shows": "own", "configs": [foyer.pk]}
    )
    assert saved.status_code == 302
    assert list(soccer_tv.configs.all()) == [foyer]

    # It previews a screen of its league while the tournament is still private.
    assert not t.is_public
    assert _show(committee, soccer_tv, preview="1").status_code == 200
    assert _show(client_for("rescue.judge"), soccer_tv, preview="1").status_code == 404


def test_saved_screen_is_public_only_and_unknown_codes_are_not_found(
    host_client, client, tournament, league
):
    screen = Screen.objects.create(tournament=tournament, name="Hall")
    screen.configs.add(_config(tournament, "Hall", league))
    assert _show(host_client, screen).status_code == 404
    # A host previews it while the tournament is still private.
    assert _show(host_client, screen, preview="1").status_code == 200
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    assert _show(client, screen).status_code == 200
    missing = reverse("tournament:saved_screen", args=[tournament.slug, "zzzzzzzz"])
    assert client.get(missing).status_code == 404


def test_screens_of_a_group_show_the_same_page_at_the_same_time(
    monkeypatch, client, public_tournament, league
):
    t = public_tournament
    group = ScreenGroup.objects.create(tournament=t, name="Halls")
    group.configs.set([_config(t, "First", league, 10), _config(t, "Second", league, 20)])
    hall = Screen.objects.create(tournament=t, name="Hall", group=group)
    door = Screen.objects.create(tournament=t, name="Door", group=group)
    # The door's own configuration is not shown while it is in the group.
    door.configs.add(_config(t, "Own", league, 30))
    _at(monkeypatch, t, 9, 0, 15)
    shown = [_show(client, s).context for s in (hall, door)]
    assert [(c["number"], c["total"], c["refresh_seconds"]) for c in shown] == [(2, 2, 15)] * 2
    assert {c["setting"].seconds for c in shown} == {20}
    assert shown[0]["next_url"] == reverse("tournament:saved_screen", args=[t.slug, hall.code])


def test_grouped_screens_of_different_shapes_change_configuration_together(
    monkeypatch, client, public_tournament, league
):
    t = public_tournament
    group = ScreenGroup.objects.create(tournament=t, name="Halls")
    group.configs.set([_config(t, "First", league, 10), _config(t, "Second", league, 20)])
    big = Screen.objects.create(tournament=t, name="Big", group=group, size="42")
    small = Screen.objects.create(tournament=t, name="Small", group=group, size="15")
    real_pages = screens_view.pages
    # The first configuration takes two pages on the big screen and one on the small one.
    monkeypatch.setattr(
        screens_view,
        "pages",
        lambda t, setting, shape, now: (
            real_pages(t, setting, shape, now)
            * (2 if setting.seconds == 10 and shape.size == "42" else 1)
        ),
    )
    _at(monkeypatch, t, 9, 0, 15)
    shown = [_show(client, s).context for s in (big, small)]
    # Second 15 is still the first configuration's second slot on both screens.
    assert [(c["setting"].seconds, c["refresh_seconds"]) for c in shown] == [(10, 5)] * 2
    _at(monkeypatch, t, 9, 0, 25)
    shown = [_show(client, s).context for s in (big, small)]
    assert [(c["setting"].seconds, c["refresh_seconds"]) for c in shown] == [(20, 15)] * 2


def test_a_screen_with_two_configurations_cycles_through_both(
    monkeypatch, client, public_tournament, league
):
    t = public_tournament
    screen = Screen.objects.create(tournament=t, name="Hall")
    screen.configs.set([_config(t, "First", league, 10), _config(t, "Second", league, 20)])
    seen = []
    # The cycle is 30 s from midnight: 0-9 the first configuration, 10-29 the second.
    for second in (5, 15, 31):
        _at(monkeypatch, t, 0, 0, second)
        response = _show(client, screen)
        context = response.context
        seen.append((context["number"], context["setting"].seconds, context["refresh_seconds"]))
        # The footer gives the page length, not the seconds left of it.
        assert f"Every {context['setting'].seconds}s" in response.content.decode()
    assert seen == [(1, 10, 5), (2, 20, 15), (1, 10, 9)]


def test_the_page_bar_starts_where_the_clock_is_on_the_page(
    monkeypatch, client, public_tournament, league
):
    t = public_tournament
    screen = Screen.objects.create(tournament=t, name="Hall")
    screen.configs.set([_config(t, "First", league, 10), _config(t, "Second", league, 20)])
    bars = []
    # The cycle is 30 s from midnight: 0-9 the first configuration, 10-29 the second.
    for second in (0, 5, 15):
        _at(monkeypatch, t, 0, 0, second)
        bars.append(_show(client, screen).context["page_bar"])
    assert bars == [
        {"seconds": 10, "elapsed": 0},
        {"seconds": 10, "elapsed": 5},
        {"seconds": 20, "elapsed": 5},
    ]


def test_a_screen_with_one_page_or_nothing_to_show_has_no_page_bar(
    client, public_tournament, league
):
    t = public_tournament
    one = Screen.objects.create(tournament=t, name="Hall")
    one.configs.add(_config(t, "Only", league))
    spare = Screen.objects.create(tournament=t, name="Spare")
    for screen in (one, spare):
        assert _show(client, screen).context.get("page_bar") is None, screen.name


def test_a_screen_with_nothing_to_show_says_so(client, public_tournament):
    screen = Screen.objects.create(tournament=public_tournament, name="Spare")
    response = _show(client, screen)
    assert response.status_code == 200
    assert "nothing to show yet" in response.content.decode()


def test_a_tv_shows_its_own_displays_or_a_tv_group_chosen_in_one_field(
    host_client, public_tournament, league
):
    t = public_tournament
    hall, wall = _config(t, "Hall", league), _config(t, "Wall", league)
    group = ScreenGroup.objects.create(tournament=t, name="Wall of TVs")
    group.configs.set([wall])
    data = {"name": "Door", "size": "42", "orientation": "landscape"}
    create = reverse("tournament:screen_create", args=[t.slug])

    group_nothing = host_client.post(create, {**data, "shows": "group", "configs": [hall.pk]})
    assert "group" in group_nothing.context["form"].errors
    assert not Screen.objects.exists()

    host_client.post(create, {**data, "shows": "own", "configs": [hall.pk]})
    tv = Screen.objects.get()
    assert list(tv.shown_configs()) == [hall]
    # Following a group keeps the TV's own displays for later.
    edit = reverse("tournament:screen_edit", args=[t.slug, tv.pk])
    host_client.post(edit, {**data, "shows": "group", "group": group.pk})
    tv.refresh_from_db()
    assert tv.group == group and list(tv.shown_configs()) == [wall]
    assert list(tv.configs.all()) == [hall]
    host_client.post(edit, {**data, "shows": "own", "configs": [hall.pk], "group": group.pk})
    tv.refresh_from_db()
    assert tv.group is None and list(tv.shown_configs()) == [hall]


def test_a_tv_may_be_created_with_no_display_and_says_it_has_nothing_to_show(
    host_client, client, public_tournament
):
    t = public_tournament
    # No display and no TV group yet: the one choice is hidden, the TV shows its own (none).
    create = reverse("tournament:screen_create", args=[t.slug])
    form = host_client.get(create).context["form"]
    assert form["shows"].is_hidden
    response = host_client.post(
        create, {"name": "Door", "size": "42", "orientation": "landscape", "shows": "own"}
    )
    assert response.status_code == 302 and response.url.endswith("/screens/#step-tvs")
    tv = Screen.objects.get()
    assert list(tv.shown_configs()) == []
    assert "nothing to show yet" in _show(client, tv).content.decode()


def _post_ready(client, t, shown, public):
    return client.post(
        reverse("tournament:screen_ready_public", args=[t.slug]),
        {"shown": shown, "public": public},
    )


def _save_ready(client, t, unticked=()):
    """Press step 3's Save as a browser does: post the page's own ``shown`` inputs and its
    checked ``public`` boxes, minus the ``unticked`` keys."""
    html = client.get(reverse("tournament:screens", args=[t.slug])).content.decode()
    shown = re.findall(r'name="shown" value="([^"]+)"', html)
    boxes = re.findall(r'<input type="checkbox"[^>]*name="public"[^>]*>', html)
    public = [re.search(r'value="([^"]+)"', box).group(1) for box in boxes if " checked" in box]
    return _post_ready(client, t, shown, [k for k in public if k not in unticked])


def test_a_ready_made_display_is_public_until_save_takes_its_tick_off(
    host_client, public_tournament, league
):
    t = public_tournament
    room = FieldFactory(tournament=t, group="room", name="Room 1")
    keys = ["next", f"next-{league.pk}", f"room-{room.pk}"]
    page = reverse("tournament:screens", args=[t.slug])
    assert {r.key: r.public for r in host_client.get(page).context["ready"]} == dict.fromkeys(
        keys, True
    )

    # Save posts every row shown and the ticked ones; an unticked row is off.
    saved = _save_ready(host_client, t, unticked=["next", f"room-{room.pk}"])
    assert saved.url == page + "#step-ready"
    off = {r.key for r in host_client.get(page).context["ready"] if not r.public}
    assert off == {"next", f"room-{room.pk}"}

    _post_ready(host_client, t, keys, keys)
    assert not HiddenReadyDisplay.objects.exists()


def test_save_changes_only_the_rows_it_was_shown_and_the_caller_may_tick(
    client_for, host_client, public_tournament, league
):
    t = public_tournament
    room = FieldFactory(tournament=t, group="room", name="Room 1")
    LeagueFactory(tournament=t, league_type="rescue", abbrev="RL", name="Rescue Line")
    league_key, room_key = f"next-{league.pk}", f"room-{room.pk}"
    page = reverse("tournament:screens", args=[t.slug])
    committee = client_for("soccer.committee")
    rows = {r.key: r.can_tick for r in committee.get(page).context["ready"]}
    # A room door spans every league, so a committee of one sport gets a pill, not a tick.
    assert rows == {"next": True, league_key: True, room_key: False}
    # Its Save turns off what it was shown; the room door, posted anyway, and a row it was
    # not shown are left as they are.
    _post_ready(committee, t, [league_key, room_key], [])
    assert set(HiddenReadyDisplay.objects.values_list("key", flat=True)) == {league_key}
    # A host's Save with a row not shown leaves that row alone.
    _post_ready(host_client, t, [room_key], [])
    assert set(HiddenReadyDisplay.objects.values_list("key", flat=True)) == {league_key, room_key}


def test_a_visitor_shows_a_public_display_and_a_tv_link_ignores_the_tick(
    client, public_tournament, league
):
    t = public_tournament
    shown = _config(t, "Soccer hall", league)
    hidden = _config(t, "Staff only", league)
    hidden.public = False
    hidden.save()
    tv = Screen.objects.create(tournament=t, name="Hall TV")
    tv.configs.set([hidden])
    show = reverse("tournament:show_display", args=[t.slug])

    response = client.get(show, {"display": f"display-{shown.pk}"})
    assert response.url.startswith(reverse("tournament:venue_screen", args=[t.slug]) + "?")
    assert f"leagues={league.abbrev}" in response.url
    # Not on the list, so no Show for it; the TV that shows it keeps working signed out.
    assert client.get(show, {"display": f"display-{hidden.pk}"}).url == reverse(
        "tournament:dashboard", args=[t.slug]
    )
    assert _show(client, tv).status_code == 200
