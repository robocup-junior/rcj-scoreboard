"""The venue screen uses the public calendar even on a laptop signed in as a host."""

import datetime

from django.urls import reverse

from core.calendar.screen import slides
from core.models import Stage, TeamEvent, tournament_tz
from core.publish.state import set_published
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    ShortLinkFactory,
    StageFactory,
    TeamFactory,
)
from core.views.join import qr_svg
from rescue.tests.factories import RescueRunFactory
from soccer.tests.factories import MatchFactory


def test_screen_rotates_the_published_schedule_and_interview_room(
    host_client, public_tournament, stage
):
    t = public_tournament
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    field = FieldFactory(tournament=t)
    match = MatchFactory(stage=stage, scheduled_start=start, field=field)
    MatchFactory(stage=stage, scheduled_start=start, field=field, visibility="internal")
    room = FieldFactory(tournament=t, group="room", name="Room B")
    talk = TeamEvent.objects.create(
        tournament=t,
        kind="interview",
        name="Robot design",
        public=True,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    talk.teams.add(match.home_team)
    talk.fields.add(room)
    set_published([talk], "publish")
    talk.name = "Unannounced revision"
    talk.save()
    rescue = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    RescueRunFactory(
        stage=StageFactory(
            league=rescue, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
        ),
        start_time=start,
        team=TeamFactory(league=rescue),
    )
    path = reverse("tournament:venue_screen", args=[t.slug])
    screen = host_client.get(path).context
    assert {row["label"] for row in screen["current"]["rows"]} == {"IR", "RL"}
    first = host_client.get(path, {"league": "ir"}).context
    assert [row["title"] for row in first["current"]["rows"]] == [
        f"{match.home_team.name} - {match.away_team.name}"
    ]
    assert first["landing"]["url"].endswith(
        reverse("tournament:league_detail", args=[t.slug, "IR"])
    )
    second = host_client.get(first["next_url"]).context
    (row,) = second["current"]["rows"]
    assert (row["title"], row["where"], row["time"]) == (
        f"Robot design · {match.home_team.name}",
        "Room B",
        "10:00",
    )
    assert second["next_url"] == f"{path}?league=IR"
    pinned = host_client.get(path, {"league": "IR", "panel": "interviews"}).context
    assert pinned["next_url"] == f"{path}?league=IR&panel=interviews"
    assert pinned["current"] == second["current"]


def test_short_link_qr_if_configured_and_direct_link_otherwise(host_client, public_tournament):
    t = public_tournament
    path = reverse("tournament:dashboard", args=[t.slug])
    link = ShortLinkFactory(target_url="http://testserver" + path)
    short_url = "http://testserver" + reverse("core:shortlink_redirect", args=[link.code])
    landing, display = host_client.get(path).context["share_links"]
    assert landing["qr"] == qr_svg(short_url, title="QR code for public page")
    assert display["url"] == "http://testserver" + reverse("tournament:venue_screen", args=[t.slug])
    assert host_client.get(display["url"]).context["landing"]["url"] == short_url


def test_finished_slots_drop_out_but_every_simultaneous_start_fits():
    now = datetime.datetime(2027, 3, 5, 10, 0, tzinfo=datetime.UTC)
    day = now.date().isoformat()
    data = {
        "days": [{"date": day, "short": "Fri 5 Mar"}],
        "tables": [],
        "leagues": [],
        "teams": [],
        "matches": [],
        "events": [
            {
                "id": n,
                "name": f"Team {n}",
                "kind": "interview",
                "kindLabel": "Interview",
                "segments": [{"day": day, "start": start, "end": start + 10}],
                "scope": {"teams": []},
                "url": None,
            }
            for n, start in enumerate([590, 595, *([610] * 5), 620])
        ],
    }
    pages = slides(data, now, "")
    assert [[r["title"] for r in page["rows"]] for page in pages] == [
        ["Team 1", "Team 2", "Team 3", "Team 4", "Team 5"],
        ["Team 6"],
    ]
    assert not slides(data, now + datetime.timedelta(hours=1), "")


def _two_leagues(t, stage):
    """IR (the ``stage`` fixture's soccer league) and RL (Rescue) each with a slot at 10:00, SV
    with one that is never chosen, and one interview of an IR and an RL team."""
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    field = FieldFactory(tournament=t, name="T1")
    match = MatchFactory(stage=stage, scheduled_start=start, field=field)
    rescue = LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    run = RescueRunFactory(
        stage=StageFactory(
            league=rescue, league_app="rescue", stage_type="line", status=Stage.Status.OPEN
        ),
        start_time=start,
        team=TeamFactory(league=rescue),
    )
    other = LeagueFactory(tournament=t, abbrev="SV")
    MatchFactory(stage=StageFactory(league=other), scheduled_start=start, field=field)
    talk = TeamEvent.objects.create(
        tournament=t,
        kind="interview",
        name="Joint interview",
        public=True,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=30),
    )
    talk.teams.add(match.home_team, run.team)
    set_published([talk], "publish")


def _screen(client, t, query):
    return client.get(reverse("tournament:venue_screen", args=[t.slug]) + query)


def test_a_link_with_no_league_is_refused_with_a_message(client, public_tournament, league):
    for query in ("?mode=rotate", "?mode=combined&leagues=", "?leagues=,"):
        response = _screen(client, public_tournament, query)
        assert response.status_code == 400, query
        html = response.content.decode()
        assert "No league chosen" in html
        assert 'http-equiv="refresh"' not in html
        assert "<ol>" not in html


def test_an_unknown_league_or_mode_is_not_found(client, public_tournament, league):
    assert _screen(client, public_tournament, "?mode=rotate&leagues=IR,XX").status_code == 404
    assert _screen(client, public_tournament, "?mode=sideways&leagues=IR").status_code == 404


def test_combined_shows_every_chosen_league_in_one_list_naming_each_row(
    client, public_tournament, stage
):
    t = public_tournament
    _two_leagues(t, stage)
    first = _screen(client, t, "?mode=combined&leagues=IR,RL").context
    assert first["current"]["title"] == "Schedule"
    assert [row["label"] for row in first["current"]["rows"]] == ["IR", "RL"]
    assert [lg.abbrev for lg in first["leagues"]] == ["IR", "RL"]
    second = client.get(first["next_url"]).context
    assert second["current"]["title"] == "Interviews"
    assert [row["label"] for row in second["current"]["rows"]] == ["IR RL"]
    assert first["total"] == 2


def test_rotate_shows_one_league_per_page_in_turn(client, public_tournament, stage):
    t = public_tournament
    _two_leagues(t, stage)
    pages = []
    url = reverse("tournament:venue_screen", args=[t.slug]) + "?mode=rotate&leagues=IR,RL"
    for _ in range(4):
        ctx = client.get(url).context
        pages.append(
            (ctx["current"]["league"].abbrev, ctx["current"]["title"], ctx["current"]["rows"])
        )
        url = ctx["next_url"]
    assert [(abbrev, title) for abbrev, title, _ in pages] == [
        ("IR", "Schedule"),
        ("RL", "Schedule"),
        ("IR", "Interviews"),
        ("RL", "Interviews"),
    ]
    assert [row["label"] for row in pages[0][2]] == ["IR"]
    assert [row["label"] for row in pages[1][2]] == ["RL"]
    # After the last page the screen starts again with the first.
    assert client.get(url).context["number"] == 1


def test_the_link_holds_the_leagues_and_mode_in_either_form(client, public_tournament, stage):
    t = public_tournament
    _two_leagues(t, stage)
    path = reverse("tournament:venue_screen", args=[t.slug])
    chooser = _screen(client, t, "?leagues=IR&leagues=rl&mode=combined").context
    typed = _screen(client, t, "?leagues=IR,RL&mode=combined").context
    assert chooser["current"] == typed["current"]
    assert (
        chooser["next_url"] == typed["next_url"] == f"{path}?leagues=IR%2CRL&mode=combined&slide=2"
    )
    # Without a mode the leagues rotate.
    assert _screen(client, t, "?leagues=IR,RL").context["mode"] == "rotate"


def test_panel_dots_and_the_count_are_one_element(client, public_tournament, stage):
    t = public_tournament
    _two_leagues(t, stage)
    html = _screen(client, t, "?mode=rotate&leagues=IR,RL&slide=2").content.decode()
    start = html.index('class="venue-dots"')
    dots = html[start : html.index("</a>", start)]
    assert dots.count('class="dot') == 4
    assert dots.count('class="dot on"') == 1
    assert dots.index('class="dot on"') > dots.index('class="dot"')
    assert "Panel 2 of 4" in dots
