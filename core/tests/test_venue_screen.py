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


def test_a_room_link_hides_private_interviews_and_the_share_links_use_the_short_link_qr(
    host_client, public_tournament
):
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

    # The share links: a QR for the short link if configured, the direct link otherwise.
    path = reverse("tournament:dashboard", args=[t.slug])
    link = ShortLinkFactory(target_url="http://testserver" + path)
    short_url = "http://testserver" + reverse("core:shortlink_redirect", args=[link.code])
    landing, display = host_client.get(path).context["share_links"]
    assert landing["qr"] == qr_svg(short_url, title="QR code for the public page")
    assert display["url"] == "http://testserver" + reverse("tournament:venue_screen", args=[t.slug])
    assert host_client.get(display["url"]).context["landing"]["url"] == short_url


def _screen(client, t, query):
    return client.get(reverse("tournament:venue_screen", args=[t.slug]) + query)


def test_the_screen_link_names_its_leagues_and_mode_and_draws_its_pages(
    client, public_tournament, stage
):
    t = public_tournament
    venue_screen_world(t, stage)
    path = reverse("tournament:venue_screen", args=[t.slug])
    # The link holds the leagues and the mode in either form.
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

    # Combined shows every chosen league in one list, naming each row.
    upcoming, interviews = typed["sections"]
    assert [row["label"] for row in upcoming["rows"]] == ["IR", "RL"]
    assert [row["label"] for row in interviews["rows"]] == ["IR RL"]
    assert [lg.abbrev for lg in typed["leagues"]] == ["IR", "RL"]
    assert typed["total"] == 1

    # Rotate shows one league per page in turn.
    pages = []
    url = path + "?mode=rotate&leagues=IR,RL"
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

    # The page dots and the count are one element.
    html = _screen(client, t, "?mode=rotate&leagues=IR,RL&every=30&slide=2").content.decode()
    assert 'http-equiv="refresh" content="30;' in html
    start = html.index('class="venue-dots"')
    dots = html[start : html.index("</a>", start)]
    assert dots.count('class="dot') == 2
    assert dots.count('class="dot on"') == 1
    assert dots.index('class="dot on"') > dots.index('class="dot"')
    assert "Page 2 of 2 · Every 30s" in dots

    # The portrait shape, and no QR from the link.
    html = _screen(client, t, "?leagues=IR&size=27&orient=portrait&qr=0").content.decode()
    assert 'class="venue screen--27 screen--portrait" style="--columns: 1; --rows: 25"' in html
    assert "venue-scan" not in html
    assert "orient=portrait" in html[html.index('http-equiv="refresh"') :]


def test_an_odd_screen_link_is_refused_or_falls_back_and_a_private_tournament_shows_a_preview(
    host_client, public_tournament
):
    t = public_tournament
    path = reverse("tournament:venue_screen", args=[t.slug])
    # No league yet: the bare link shows nothing and looks again, never "No league chosen".
    empty = host_client.get(path)
    assert empty.status_code == 200
    again = host_client.get(empty.context["next_url"])
    assert again.status_code == 200
    assert "No league chosen" not in again.content.decode()
    # A league added later shows on the next refresh and through the panel links.
    LeagueFactory(tournament=t, abbrev="IR")
    later = host_client.get(again.context["next_url"]).context
    assert [lg.abbrev for lg in later["setting"].leagues] == ["IR"]
    for link in later["panel_links"]:
        assert "leagues" not in link["url"], link["label"]

    # A link with no league named is refused with a message.
    for query in ("?mode=rotate", "?mode=combined&leagues=", "?leagues=,"):
        response = _screen(host_client, t, query)
        assert response.status_code == 400, query
        html = response.content.decode()
        assert "No league chosen" in html
        assert 'http-equiv="refresh"' not in html
        assert "<ol>" not in html

    # An unknown league is not found and an unknown mode rotates.
    assert _screen(host_client, t, "?mode=rotate&leagues=IR,XX").status_code == 404
    sideways = _screen(host_client, t, "?mode=sideways&leagues=IR")
    assert sideways.context["setting"].mode == "rotate"
    # A digit that is not ASCII (a superscript two) or a number too long for int() takes the
    # default, as any odd value does.
    for odd in ("%C2%B2", "1" * 5000):
        found = _screen(host_client, t, f"?leagues=IR&every={odd}")
        assert (found.status_code, found.context["setting"].seconds) == (200, 15)
    # The configurator may frame the screen.
    assert sideways["X-Frame-Options"] == "SAMEORIGIN"

    # A private tournament shows only a host's preview.
    t.is_public = False
    t.save(update_fields=["is_public"])
    assert host_client.get(path, {"leagues": "IR"}).status_code == 404
    preview = host_client.get(path, {"leagues": "IR", "preview": "1"})
    assert preview.status_code == 200
    assert "preview=1" in preview.context["next_url"]
    host_client.logout()
    assert host_client.get(path, {"leagues": "IR", "preview": "1"}).status_code != 200
