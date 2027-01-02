"""The livestream overlay of a field: which match it shows, to whom, and how its link gets to OBS."""

import datetime as dt
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import tournament_tz
from core.tests.factories import FieldFactory, TournamentFactory
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.live_page import live
from soccer.views.display import upcoming_matches
from soccer.views.overlay import last_and_next

pytestmark = pytest.mark.django_db
MIN = dt.timedelta(minutes=1)


@pytest.fixture
def field(public_tournament):
    return FieldFactory(tournament=public_tournament)


def _match(stage, field, minutes, **kwargs):
    return MatchFactory(
        stage=stage,
        field=field,
        scheduled_start=timezone.now() + minutes * MIN,
        duration=25 * MIN,
        **kwargs,
    )


def _get(client, field):
    return client.get(reverse("soccer:field_overlay", args=[field.tournament.slug, field.pk]))


def _shown(client, field):
    resp = _get(client, field)
    assert resp.status_code == 200
    match, html = resp.context["match"], resp.content.decode()
    assert ('<main id="overlay-match" class="is-idle">' in html) == (match is None)
    if match:
        assert match.public_home_label in html and match.public_away_label in html
        assert html.count("data-live=") == 1 and f'data-live="{match.pk}"' in html
    return match


def test_it_shows_the_newest_match_on_its_field_or_nothing(client, stage, field):
    elsewhere = FieldFactory(tournament=field.tournament)
    first, second = _match(stage, field, -30), _match(stage, field, -2)
    live(first)
    live(second)  # the first one's phone is still on
    assert _shown(client, field) == second
    assert _shown(client, elsewhere) is None
    report_match(second, 0, 0)
    assert _shown(client, field) == first
    report_match(first, 2, 1)
    assert _shown(client, field) is None


@pytest.mark.sweep
def test_only_a_soccer_field_of_the_tournament_has_one(client, public_tournament, stage):
    room = FieldFactory(tournament=public_tournament, group="room")
    assert _get(client, room).status_code == 404
    theirs = FieldFactory()
    url = reverse("soccer:field_overlay", args=[public_tournament.slug, theirs.pk])
    assert client.get(url).status_code == 404


def test_the_displays_page_offers_the_link_of_each_soccer_field(host_client, field):
    room = FieldFactory(tournament=field.tournament, group="room", name="Quiet room")
    slug = field.tournament.slug
    html = host_client.get(reverse("tournament:screens", args=[slug])).content.decode()
    path = reverse("soccer:field_overlay", args=[slug, field.pk])
    assert f'data-copy-text="http://testserver{path}?key=' in html
    assert reverse("soccer:field_overlay", args=[slug, room.pk]) not in html


NOON = dt.datetime(2026, 6, 18, 12, tzinfo=dt.UTC)


def test_between_two_matches_it_shows_the_last_result_and_the_next_match(stage, field):
    elsewhere = FieldFactory(tournament=field.tournament)

    def at(minutes, over=None, where=field):
        match = MatchFactory(
            stage=stage, field=where, scheduled_start=NOON + minutes * MIN, duration=25 * MIN
        )
        if over is not None:
            report_match(match, 2, 1)
            match.refresh_from_db()
            match.reported_at = NOON + over * MIN
            match.save()
        return match

    def shown(minutes):
        now = NOON + minutes * MIN
        upcoming = upcoming_matches(field.tournament)
        return last_and_next(field.tournament, field, upcoming, now)

    at(-1440, over=-1410)  # yesterday's last match says nothing about today
    at(1440)
    at(-20, over=1, where=elsewhere)
    at(8, where=elsewhere)
    assert shown(0) == []
    following = at(30)
    assert shown(0) == [following]
    at(-60, over=-30)
    last = at(-25, over=0)
    # The result stands in front for three minutes, then the next match does.
    assert shown(2) == [last, following]
    assert shown(4) == [following, last]
    assert shown(2)[0].result == "2\N{EN DASH}1"


def _key(link):
    return parse_qs(urlsplit(link).query)["key"][0]


def test_a_key_opens_the_overlays_of_a_private_tournament_until_it_is_over(
    host_client, tournament, field
):
    client = Client()  # OBS, or a volunteer without an account
    tournament.is_public = False
    tournament.start_date = tournament.end_date = (
        timezone.now().astimezone(tournament_tz(tournament)).date()
    )
    tournament.save()
    guide = reverse("soccer:overlays", args=[tournament.slug])
    link = host_client.get(guide).context["fields"][0].link
    key = {"key": _key(link)}
    overlay = reverse("soccer:field_overlay", args=[tournament.slug, field.pk])
    scores = reverse("soccer:live_scores", args=[tournament.slug])
    for url in (guide, overlay, scores):
        assert client.get(url).status_code == 302  # to the sign-in page
        assert client.get(url, key).status_code == 200
        assert client.get(url, {"key": f"{key['key']}x"}).status_code == 302
    assert client.get(guide, key).context["fields"][0].link == link
    assert f"{scores}?{urlencode(key)}" in client.get(overlay, key).content.decode()
    schedule = reverse("soccer:schedule", args=[tournament.slug])
    assert client.get(schedule, key).status_code == 302

    other = TournamentFactory(is_public=False)
    assert client.get(reverse("soccer:overlays", args=[other.slug]), key).status_code == 302
    tournament.start_date = tournament.end_date = tournament.end_date - dt.timedelta(days=1)
    tournament.save()
    assert client.get(overlay, key).status_code == 302


def test_the_link_to_drag_names_the_source_in_obs(client, field):
    page = client.get(reverse("soccer:overlays", args=[field.tournament.slug]))
    (shown,) = page.context["fields"]
    assert "key=" not in shown.link  # a visitor's own access is enough
    # OBS reads the name with %20 only, and removes the parameter.
    assert shown.drag_link.endswith(f"?layer-name=Score%20{quote(field.name)}")
