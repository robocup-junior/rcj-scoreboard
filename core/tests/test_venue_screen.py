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
