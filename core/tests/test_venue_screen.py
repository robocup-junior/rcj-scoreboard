"""The venue screen uses the public calendar even on a laptop signed in as a host."""

import datetime

from django.urls import reverse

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
from tests.helpers import venue_screen_world


def _rows(section):
    return [row["title"] for row in section["rows"]]


def test_screen_shows_the_published_schedule_and_interview_room_on_one_page(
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
    # No league named at all: every league, in turn.
    every = host_client.get(path).context
    assert [lg.abbrev for lg in every["setting"].leagues] == ["IR", "RL"]
    assert every["total"] == 2
    first = host_client.get(path, {"league": "ir"}).context
    upcoming, interviews = first["sections"]
    assert _rows(upcoming) == [f"{match.home_team.name} - {match.away_team.name}"]
    (row,) = interviews["rows"]
    assert (row["title"], row["where"], row["time"]) == (
        f"Robot design · {match.home_team.name}",
        "Room B",
        "10:00",
    )
    assert first["total"] == 1
    assert first["next_url"] == f"{path}?leagues=IR&size=42&orient=landscape"
    assert first["landing"]["url"].endswith(
        reverse("tournament:league_detail", args=[t.slug, "IR"])
    )
    links = {link["label"]: link["url"] for link in first["panel_links"]}
    pinned = host_client.get(links["Interviews"]).context
    assert [s["title"] for s in pinned["sections"]] == ["Interviews"]
    assert {link["label"] for link in pinned["panel_links"] if link["current"]} == {"Interviews"}


def test_room_link_refreshes_without_exposing_private_interviews(host_client, public_tournament):
    t = public_tournament
    room = FieldFactory(tournament=t, group="room", name="Private studio")
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    event = TeamEvent.objects.create(
        tournament=t,
        name="Committee only",
        kind="interview",
        public=False,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=15),
    )
    event.fields.add(room)
    set_published([event], "publish")

    (listed,) = host_client.get(reverse("tournament:screens", args=[t.slug])).context["ready"]
    response = host_client.get(listed.link)
    assert response.context["door"] == {"room": "", "current": [], "upcoming": []}
    assert response.context["next_url"] == reverse(
        "tournament:venue_screen", args=[t.slug], query={"room": room.pk}
    )
    assert room.name not in response.content.decode()


def test_short_link_qr_if_configured_and_direct_link_otherwise(host_client, public_tournament):
    t = public_tournament
    path = reverse("tournament:dashboard", args=[t.slug])
    link = ShortLinkFactory(target_url="http://testserver" + path)
    short_url = "http://testserver" + reverse("core:shortlink_redirect", args=[link.code])
    landing, display = host_client.get(path).context["share_links"]
    assert landing["qr"] == qr_svg(short_url, title="QR code for public page")
    assert display["url"] == "http://testserver" + reverse("tournament:venue_screen", args=[t.slug])
    assert host_client.get(display["url"]).context["landing"]["url"] == short_url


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
        assert response.context.get("page_bar") is None


def test_a_link_with_no_league_named_keeps_every_league_when_it_refreshes(
    client, public_tournament
):
    t = public_tournament
    path = reverse("tournament:venue_screen", args=[t.slug])
    # No league yet: the bare link shows nothing and looks again, never "No league chosen".
    empty = client.get(path)
    assert empty.status_code == 200
    again = client.get(empty.context["next_url"])
    assert again.status_code == 200
    assert "No league chosen" not in again.content.decode()
    # A league added later shows on the next refresh and through the panel links.
    LeagueFactory(tournament=t, abbrev="IR")
    later = client.get(again.context["next_url"]).context
    assert [lg.abbrev for lg in later["setting"].leagues] == ["IR"]
    for link in later["panel_links"]:
        assert "leagues" not in link["url"], link["label"]


def test_an_unknown_league_is_not_found_and_an_unknown_mode_rotates(
    client, public_tournament, league
):
    assert _screen(client, public_tournament, "?mode=rotate&leagues=IR,XX").status_code == 404
    sideways = _screen(client, public_tournament, "?mode=sideways&leagues=IR")
    assert sideways.context["setting"].mode == "rotate"
    # A digit that is not ASCII (a superscript two) or a number too long for int() takes the
    # default, as any odd value does.
    for odd in ("%C2%B2", "1" * 5000):
        found = _screen(client, public_tournament, f"?leagues=IR&every={odd}")
        assert (found.status_code, found.context["setting"].seconds) == (200, 15)


def test_combined_shows_every_chosen_league_in_one_list_naming_each_row(
    client, public_tournament, stage
):
    t = public_tournament
    venue_screen_world(t, stage)
    screen = _screen(client, t, "?mode=combined&leagues=IR,RL").context
    upcoming, interviews = screen["sections"]
    assert [row["label"] for row in upcoming["rows"]] == ["IR", "RL"]
    assert [row["label"] for row in interviews["rows"]] == ["IR RL"]
    assert [lg.abbrev for lg in screen["leagues"]] == ["IR", "RL"]
    assert screen["total"] == 1


def test_rotate_shows_one_league_per_page_in_turn(client, public_tournament, stage):
    t = public_tournament
    venue_screen_world(t, stage)
    pages = []
    url = reverse("tournament:venue_screen", args=[t.slug]) + "?mode=rotate&leagues=IR,RL"
    for _ in range(2):
        ctx = client.get(url).context
        pages.append((ctx["league"].abbrev, ctx["sections"]))
        # A link has no clock: each page opens with the bar empty.
        assert ctx["page_bar"] == {"seconds": 15, "elapsed": 0}
        url = ctx["next_url"]
    assert [abbrev for abbrev, _ in pages] == ["IR", "RL"]
    for abbrev, sections in pages:
        assert [s["title"] for s in sections] == ["Up next", "Interviews"]
        assert [row["label"] for row in sections[0]["rows"]] == [abbrev]
    # After the last page the screen starts again with the first.
    assert client.get(url).context["number"] == 1


def test_the_link_holds_the_leagues_and_mode_in_either_form(client, public_tournament, stage):
    t = public_tournament
    venue_screen_world(t, stage)
    path = reverse("tournament:venue_screen", args=[t.slug])
    chooser = _screen(client, t, "?leagues=IR&leagues=rl&mode=combined").context
    typed = _screen(client, t, "?leagues=IR,RL&mode=combined").context
    assert chooser["sections"] == typed["sections"]
    assert (
        chooser["next_url"]
        == typed["next_url"]
        == f"{path}?leagues=IR%2CRL&mode=combined&size=42&orient=landscape"
    )
    # Without a mode the leagues rotate.
    assert _screen(client, t, "?leagues=IR,RL").context["setting"].mode == "rotate"


def test_page_dots_and_the_count_are_one_element(client, public_tournament, stage):
    t = public_tournament
    venue_screen_world(t, stage)
    html = _screen(client, t, "?mode=rotate&leagues=IR,RL&every=30&slide=2").content.decode()
    assert 'http-equiv="refresh" content="30;' in html
    start = html.index('class="venue-dots"')
    dots = html[start : html.index("</a>", start)]
    assert dots.count('class="dot') == 2
    assert dots.count('class="dot on"') == 1
    assert dots.index('class="dot on"') > dots.index('class="dot"')
    assert "Page 2 of 2 · Every 30s" in dots


def test_portrait_shape_and_no_qr_from_the_link(client, public_tournament, stage):
    t = public_tournament
    venue_screen_world(t, stage)
    html = _screen(client, t, "?leagues=IR&size=27&orient=portrait&qr=0").content.decode()
    assert 'class="venue screen--27 screen--portrait" style="--columns: 1; --rows: 25"' in html
    assert "venue-scan" not in html
    assert "orient=portrait" in html[html.index('http-equiv="refresh"') :]


def test_a_private_tournament_shows_only_a_hosts_preview(host_client, tournament, league):
    path = reverse("tournament:venue_screen", args=[tournament.slug])
    assert host_client.get(path, {"leagues": "IR"}).status_code == 404
    preview = host_client.get(path, {"leagues": "IR", "preview": "1"})
    assert preview.status_code == 200
    assert "preview=1" in preview.context["next_url"]
    host_client.logout()
    assert host_client.get(path, {"leagues": "IR", "preview": "1"}).status_code != 200


def test_the_configurator_may_frame_the_screen(client, public_tournament, league):
    response = _screen(client, public_tournament, "?leagues=IR")
    assert response["X-Frame-Options"] == "SAMEORIGIN"
