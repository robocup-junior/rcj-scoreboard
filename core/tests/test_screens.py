"""Saved displays: the Displays pages, the screen a TV opens by its code and a visitor's Show."""

import datetime
import re

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.formats import date_format
from django.utils.translation import pgettext

from core.calendar.ready_displays import display_path
from core.calendar.screen import pages
from core.calendar.screen_setting import Setting
from core.i18n import catalogs
from core.models import HiddenReadyDisplay, Screen, ScreenConfig, ScreenGroup, tournament_tz
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

ONE_DAY = datetime.timedelta(days=1)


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


def _language(response):
    return re.search(r'<html lang="([^"]+)"', response.content.decode()).group(1)


def _show(client, screen, **query):
    return client.get(
        reverse("tournament:saved_screen", args=[screen.tournament.slug, screen.code]), query
    )


def test_host_creates_edits_and_deletes_displays_tv_groups_and_tvs(
    host_client, public_tournament, league
):
    """The whole host flow through the forms, ~25 requests."""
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
    [token] = re.findall(r'name="token" value="([^"]+)"', edit.content.decode())
    host_client.post(
        url("screen_config_edit", config.pk),
        {**config_data, "name": "Hall A", "token": token, "csrfmiddlewaretoken": "page"},
    )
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

    # No display and no TV group yet: the one choice is hidden, the TV shows its own (none).
    create = url("screen_create")
    assert host_client.get(create).context["form"]["shows"].is_hidden
    response = host_client.post(
        create, {"name": "Door", "size": "42", "orientation": "landscape", "shows": "own"}
    )
    assert response.status_code == 302 and response.url.endswith("/screens/#step-tvs")
    empty = Screen.objects.get()
    assert list(empty.shown_configs()) == []
    assert "nothing to show yet" in _show(Client(), empty).content.decode()
    empty.delete()

    # A TV shows its own displays or a TV group, chosen in one field.
    hall, wall = _config(t, "Hall", league), _config(t, "Wall", league)
    group = ScreenGroup.objects.create(tournament=t, name="Wall of TVs")
    group.configs.set([wall])
    data = {"name": "Door", "size": "42", "orientation": "landscape"}
    group_nothing = host_client.post(create, {**data, "shows": "group", "configs": [hall.pk]})
    assert "group" in group_nothing.context["form"].errors
    assert not Screen.objects.exists()
    host_client.post(create, {**data, "shows": "own", "configs": [hall.pk]})
    tv = Screen.objects.get()
    assert list(tv.shown_configs()) == [hall]
    # Following a group keeps the TV's own displays for later.
    edit_tv = url("screen_edit", tv.pk)
    host_client.post(edit_tv, {**data, "shows": "group", "group": group.pk})
    tv.refresh_from_db()
    assert tv.group == group and list(tv.shown_configs()) == [wall]
    assert list(tv.configs.all()) == [hall]
    host_client.post(edit_tv, {**data, "shows": "own", "configs": [hall.pk], "group": group.pk})
    tv.refresh_from_db()
    assert tv.group is None and list(tv.shown_configs()) == [hall]


def test_screens_are_managed_by_committees_of_their_own_leagues_only(
    client_for, tournament, league
):
    """A committee and a judge against one world of configs, groups and TVs: many requests."""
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
    Screen.objects.create(tournament=t, name="Wall TV", group=rescue_wall)
    committee = client_for("soccer.committee")
    # The gate (judge 403) and the other sport's rows (404) are pinned by the access matrix
    # (``SCREEN_ROWS``); here is what a committee is shown and may save.
    page = committee.get(url("screens"))
    assert page.status_code == 200
    shown = {row.name for key in ("screens", "groups", "configs") for row in page.context[key]}
    assert shown == {"Soccer hall", "Soccer TV"}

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


def test_a_tv_group_of_several_shapes_turns_together_and_reads_its_data_once(
    monkeypatch, public_tournament, stage
):
    """Enough matches to fill a second page of the largest shape, and a request per TV and
    second."""
    t = public_tournament
    small_league = LeagueFactory(tournament=t, order=stage.league.order + 1)
    small_stage = StageFactory(league=small_league)
    for n in range(24):
        MatchFactory(
            stage=stage if n else small_stage,
            field=FieldFactory(tournament=t, name=f"Field {n:02d}"),
            scheduled_start=datetime.datetime.combine(
                t.start_date, datetime.time(14), tzinfo=tournament_tz(t)
            ),
        )
    matches = _config(t, "Matches", stage.league, 10)
    matches.leagues.add(small_league)
    matches.panels, matches.per_location = ["next"], 1
    matches.save()
    group = ScreenGroup.objects.create(tournament=t, name="Halls")
    standings = _config(t, "Standings", stage.league, 20)
    standings.panels = ["standings"]
    standings.save()
    group.configs.set([matches, standings])
    big = Screen.objects.create(tournament=t, name="Big", group=group, size="42")
    _at(monkeypatch, t, 9, 0, 0)
    with CaptureQueriesContext(connection) as one_shape:
        _show(Client(), big)
    small = Screen.objects.create(tournament=t, name="Small", group=group, size="15")
    Screen.objects.create(tournament=t, name="Door", group=group, size="27", orientation="portrait")
    with CaptureQueriesContext(connection) as three_shapes:
        _show(Client(), big)
    assert len(three_shapes) == len(one_shape)

    # The 23 matches of the first league take two pages on the big screen, one on the small one,
    # which shows it again while the big one is on its second.
    setting = Setting.from_config(matches)
    own = {s: pages(t, setting, s.shape(), timezone.now()) for s in (big, small)}
    assert [len(found) for found in own.values()] == [3, 2]
    for second, slot, left in ((0, 0, 10), (9, 0, 1), (10, 1, 10), (29, 2, 1), (30, None, 20)):
        _at(monkeypatch, t, 9, 0, second)
        for screen in (big, small):
            shown = _show(Client(), screen).context
            assert (shown["total"], shown["refresh_seconds"]) == (4, left), (screen, second)
            if slot is None:
                assert shown["setting"].seconds == 20, screen
                continue
            page = own[screen][slot % len(own[screen])]
            assert (shown["league"], shown["sections"]) == (page.league, page.sections), second


def test_the_tvs_of_a_group_share_the_schedule_but_never_a_language(
    monkeypatch, public_tournament, stage
):
    """Two TVs of different shapes show a German display and one in the browser's language in
    turn, opened by an English and a German browser in between each other."""
    t = public_tournament
    start = datetime.datetime.combine(t.start_date, datetime.time(14), tzinfo=tournament_tz(t))
    MatchFactory(stage=stage, field=FieldFactory(tournament=t), scheduled_start=start)
    german, free = _config(t, "A German", stage.league), _config(t, "Free", stage.league)
    german.language = "de"
    german.save()
    group = ScreenGroup.objects.create(tournament=t, name="Halls")
    group.configs.set([german, free])
    big = Screen.objects.create(tournament=t, name="Big", group=group, size="42")
    browsers = {code: Client(headers={"accept-language": code}) for code in ("en", "de")}
    # The day before, so the panel names the day of the match.
    monkeypatch.setattr(timezone, "now", lambda: start.replace(hour=0) - ONE_DAY)
    with CaptureQueriesContext(connection) as one_shape:
        _show(browsers["en"], big)
    small = Screen.objects.create(tournament=t, name="Small", group=group, size="15")
    with CaptureQueriesContext(connection) as two_shapes:
        _show(browsers["en"], big)
    assert len(two_shapes) == len(one_shape)

    day = {}
    for code in browsers:
        with translation.override(code):
            day[code] = date_format(t.start_date, pgettext("date format", "D j M"))
    assert day["en"] != day["de"]
    for second in (0, 15, 5, 20):  # "A German" is on for 15 seconds, then "Free"
        moment = start.replace(hour=0, second=second) - ONE_DAY
        monkeypatch.setattr(timezone, "now", lambda moment=moment: moment)
        for code, browser in browsers.items():
            expected = "de" if second < 15 else code
            for screen in (big, small):
                page = _show(browser, screen)
                assert _language(page) == expected, (second, code, screen)
                (section,) = page.context["sections"]
                assert section["detail"] == day[expected], (second, code, screen)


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


def test_ready_made_displays_save_only_the_rows_shown_and_visitors_see_public_ones(
    client_for, host_client, public_tournament, league
):
    t = public_tournament
    client = Client()  # a visitor
    room = FieldFactory(tournament=t, group="room", name="Room 1")
    keys = ["next", f"next-{league.pk}", f"room-{room.pk}"]
    page = reverse("tournament:screens", args=[t.slug])
    assert {r.key: r.public for r in host_client.get(page).context["ready"]} == dict.fromkeys(
        keys, True
    )
    # A ready-made display is public until Save takes its tick off: Save posts every row shown
    # and the ticked ones; an unticked row is off.
    saved = _save_ready(host_client, t, unticked=["next", f"room-{room.pk}"])
    assert saved.url == page + "#step-ready"
    off = {r.key for r in host_client.get(page).context["ready"] if not r.public}
    assert off == {"next", f"room-{room.pk}"}
    _post_ready(host_client, t, keys, keys)
    assert not HiddenReadyDisplay.objects.exists()

    # Save changes only the rows it was shown and the caller may tick.
    LeagueFactory(tournament=t, league_type="rescue", abbrev="RL", name="Rescue Line")
    league_key, room_key = f"next-{league.pk}", f"room-{room.pk}"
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

    # A visitor shows a public display; a TV link ignores the tick.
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


def test_a_display_opens_in_its_own_language_else_in_the_browsers(
    host_client, public_tournament, league, monkeypatch
):
    monkeypatch.setattr(catalogs, "script_version", lambda language: "new")
    t = public_tournament
    FieldFactory(tournament=t, group="room", name="Room 1")
    fixed, free = _config(t, "Fixed", league), _config(t, "Free", league)
    edit = reverse("tournament:screen_config_edit", args=[t.slug, fixed.pk])
    form = host_client.get(edit).context["form"]
    data = {name: form[name].value() for name in form.fields}
    data["leagues"] = [league.pk]
    saved = host_client.post(edit, {**data, "language": "de"})
    assert saved.status_code == 302
    fixed.refresh_from_db()

    tv = Screen.objects.create(tournament=t, name="Hall TV")
    for config, english_browser_gets in ((fixed, "de"), (free, "en")):
        tv.configs.set([config])
        assert _language(_show(Client(), tv)) == english_browser_gets
        assert _language(Client().get(display_path(t.slug, config))) == english_browser_gets
    german_browser = Client(headers={"accept-language": "de"})
    assert _language(_show(german_browser, tv)) == "de"
    # The next page of the link keeps the language, and so do its panel links.
    shown = Client().get(display_path(t.slug, fixed))
    page = shown.context
    assert "lang=de" in page["next_url"]
    assert all("lang=de" in link["url"] for link in page["panel_links"])
    # The live scores make their texts in the browser, so the page loads that language's texts.
    texts = reverse("core:script_catalog", args=["de", "new"])
    assert texts in shown.content.decode()

    # The Displays page hands out links of the ready-made displays in one language.
    screens = reverse("tournament:screens", args=[t.slug])
    for query, expected in (("?lang=de", "de"), ("", "en"), ("?lang=xx", "en")):
        rows = host_client.get(screens + query).context["ready"]
        assert {row.group for row in rows} == {"Next matches", "Room doors"}
        assert {_language(Client().get(row.link)) for row in rows} == {expected}
    # English fixed on the TV wins over a German browser.
    (door,) = [r for r in host_client.get(screens + "?lang=en").context["ready"] if "room" in r.key]
    assert _language(german_browser.get(door.link)) == "en"
