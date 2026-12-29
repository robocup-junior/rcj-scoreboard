"""The livestream overlay of a field: which match it shows, and to whom."""

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import FieldFactory
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.test_live_pages import live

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
    # overlay.css hides the feed line by this: a space in the block would show it.
    assert ('<main id="overlay-match"></main>' in html) == (match is None)
    if match:
        assert match.public_home_label in html and match.public_away_label in html
        assert html.count("data-live=") == 1 and f'data-live="{match.pk}"' in html
    return match


def test_it_shows_the_match_on_its_field_then_the_next_then_nothing(client, stage, field):
    elsewhere = FieldFactory(tournament=field.tournament)
    first, second = _match(stage, field, -30), _match(stage, field, -2)
    assert _shown(client, elsewhere) is None
    live(first)  # running late: the second one's time has come, its field is still taken
    assert _shown(client, field) == first
    assert _shown(client, elsewhere) is None
    report_match(first, 2, 1)
    assert _shown(client, field) == second  # no phone yet, on by the schedule
    report_match(second, 0, 0)
    assert _shown(client, field) is None


def test_the_match_with_a_running_clock_wins_over_the_schedule(client, stage, field):
    _match(stage, field, -1)
    early = _match(stage, field, 20)
    live(early)
    assert _shown(client, field) == early


def test_an_unpublished_match_is_never_shown(client, host_client, stage, field):
    live(_match(stage, field, -1, visibility="internal"))
    assert _shown(client, field) is None
    assert _shown(host_client, field) is None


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
    assert f'data-copy-text="http://testserver{path}"' in html
    assert reverse("soccer:field_overlay", args=[slug, room.pk]) not in html
