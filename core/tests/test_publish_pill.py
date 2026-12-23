"""One publish-state pill with the decided words (FE-038, PB-001): every match and calendar item
reads "Not published", "Published" or "Published, changed since"; the match page has the status
line of a calendar item (PB-037); the calendar item page offers Unpublish (PB-038)."""

import datetime as dt
import re
import zoneinfo

import pytest
from django.template import Context, Template
from django.urls import reverse

from core.fields.locations import room
from core.models import TeamEvent
from core.team_events.writes import publish_events
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TeamFactory
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def pill(state, **extra):
    args = " ".join(f'{key}="{value}"' for key, value in extra.items())
    template = Template("{% load ui %}{% publish_pill state " + args + " %}")
    return template.render(Context({"state": state})).strip()


def at(tournament, hour, minute=0):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return dt.datetime.combine(tournament.start_date, dt.time(hour, minute), tzinfo=tz)


def item(tournament, league, name, hour=10):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name=name,
        starts_at=at(tournament, hour),
        ends_at=at(tournament, hour, 30),
    )
    event.fields.set([room(tournament, "Main hall")])
    event.leagues.set([league])
    return event


def move(event, minutes):
    """A saved change of the working values that people do not see yet."""
    event.refresh_from_db()
    event.starts_at += dt.timedelta(minutes=minutes)
    event.ends_at += dt.timedelta(minutes=minutes)
    event.save()


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SOC")


@pytest.fixture
def match(tournament, soccer):
    stage = StageFactory(league=soccer, name="Groups")
    return MatchFactory(
        stage=stage,
        sequence=1,
        code="SOC#1:01",
        home_team=TeamFactory(league=soccer, name="Home"),
        away_team=TeamFactory(league=soccer, name="Away"),
        field=FieldFactory(tournament=tournament, name="Field A"),
        scheduled_start=at(tournament, 9),
        visibility="internal",
    )


def row(html, key):
    """The calendar list's row of ``key`` (``event:3``, ``match:7``)."""
    return re.search(rf'<li [^>]*data-item="{key}".*?</li>', html, re.S).group(0)


def line(html):
    """The publish status line of an item or match page."""
    return re.search(r"<div [^>]*data-status-line.*?</div>", html, re.S).group(0)


@pytest.mark.parametrize(
    "state, words, tone",
    [
        ("draft", "Not published", "mute"),
        ("internal", "Not published", "mute"),
        ("published", "Published", "ok"),
        ("changed", "Published, changed since", "warn"),
    ],
)
def test_one_pill_says_the_state_of_a_match_or_calendar_item_in_sentence_case(state, words, tone):
    assert pill(state) == f'<span class="pill {tone}" data-publish-state="{state}">{words}</span>'


def test_the_pill_takes_a_tooltip():
    assert 'title="Differs: start time"' in pill("changed", title="Differs: start time")


def test_matches_show_the_one_pill_and_the_publish_status_line(
    host_client, tournament, soccer, match
):
    """The calendar list, the publish table and the match page for one match and three items."""
    new, seen, moved = (
        item(tournament, soccer, name, hour)
        for name, hour in (("New", 10), ("Seen", 11), ("Moved", 12))
    )
    publish_events(tournament, [seen, moved])
    move(moved, 15)
    calendar = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    query = f"?view=list&day={tournament.start_date.isoformat()}"

    # The calendar list shows every match and item with the one pill.
    html = host_client.get(calendar + query).content.decode()
    assert 'data-publish-state="draft">Not published<' in row(html, f"event:{new.pk}")
    assert 'data-publish-state="published">Published<' in row(html, f"event:{seen.pk}")
    assert ">Published, changed since<" in row(html, f"event:{moved.pk}")
    assert 'data-publish-state="internal">Not published<' in row(html, f"match:{match.pk}")
    rows = re.search(r"<section [^>]*data-list-host.*?</section>\s*</section>", html, re.S).group(0)
    words = re.sub(r"<[^>]+>", " ", rows).lower()  # what the rows say, without the markup
    assert "cal2-pill" not in rows and "draft" not in words and "internal" not in words

    # The publish table says "Not published" for the match.
    table = reverse(
        "soccer:stage_publish",
        kwargs={"slug": tournament.slug, "abbrev": "SOC", "pk": match.stage_id},
    )
    html = host_client.get(table).content.decode()
    assert 'data-publish-state="internal">Not published<' in html
    assert ">Internal<" not in html

    # The match page has the publish status line.
    page = reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "number": match.number})
    status = line(host_client.get(page).content.decode())
    assert 'data-state="internal"' in status and "<strong>Not published</strong>" in status
    assert "Only the organizers see it" in status

    publishing.set_visibility(tournament, [match.pk], publishing.PUBLISH)
    html = host_client.get(calendar + query).content.decode()
    assert 'data-publish-state="published">Published<' in row(html, f"match:{match.pk}")
    status = line(host_client.get(page).content.decode())
    assert 'data-state="published"' in status and "<strong>Published</strong>" in status

    match.refresh_from_db()
    match.field = FieldFactory(tournament=tournament, name="Field B")
    match.save()
    status = line(host_client.get(page).content.decode())
    assert "<strong>Published, changed since</strong>" in status and "field" in status


def take_back_button(html):
    return re.search(r"<button[^>]*data-item-take-back[^>]*>", html).group(0)


def take_back_token(client, tournament, event):
    page = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": event.pk})
    html = client.get(page).content.decode()
    return re.search(r'name="token" value="([^"]*)" data-item-token', html).group(1)


def test_the_item_page_offers_publish_take_back_and_the_change_buttons_by_state(
    host_client, client_for, tournament, soccer
):
    """One item walked through its states (page load per state, stale and real take back, committee scope)."""
    event = item(tournament, soccer, "Walk-in")
    page = reverse("tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": event.pk})
    take_back = reverse(
        "tournament:team_event_take_back", kwargs={"slug": tournament.slug, "pk": event.pk}
    )

    html = host_client.get(page).content.decode()
    assert re.search(r'data-state-badge><span class="pill mute"[^>]*>Not published<', html)
    assert " hidden" in take_back_button(html)
    assert re.search(r"data-item-publish>Publish</a>", html)

    publish_events(tournament, [event])
    html = host_client.get(page).content.decode()
    assert re.search(r'data-state-badge><span class="pill ok"[^>]*>Published<', html)
    assert " hidden" not in take_back_button(html) and ">Unpublish&hellip;<" in html
    assert 'data-confirm-label="Unpublish"' in html

    move(event, 15)
    html = host_client.get(page).content.decode()
    assert re.search(
        r'data-state-badge><span class="pill warn"[^>]*>Published, changed since<', html
    )
    assert "Publish the change" in html and "Reset to published version" in html
    assert " hidden" not in take_back_button(html)

    # Take back from a stale page keeps the newer published version.
    token = take_back_token(host_client, tournament, event)
    move(event, 15)
    publish_events(tournament, [TeamEvent.objects.get(pk=event.pk)])  # someone else publishes
    response = host_client.post(take_back, {"token": token}, follow=True)
    event.refresh_from_db()
    assert event.published_at is not None and event.publish_state == "published"
    assert "Nothing was saved." in response.content.decode()

    # Take back makes a published item not published.
    move(event, 15)
    token = take_back_token(host_client, tournament, event)
    response = host_client.post(take_back, {"token": token}, follow=True)
    event.refresh_from_db()
    assert event.published_at is None and event.published_snapshot is None
    assert "Unpublished Walk-in" in response.content.decode()
    assert "<strong>Not published</strong>" in line(response.content.decode())

    # Take back stays with the caller's own leagues.
    rescue = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    other = item(tournament, rescue, "Rescue walk-in")
    publish_events(tournament, [other])
    committee = client_for("soccer.committee")
    other_page = reverse(
        "tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": other.pk}
    )
    other_back = reverse(
        "tournament:team_event_take_back", kwargs={"slug": tournament.slug, "pk": other.pk}
    )
    assert "data-item-take-back" not in committee.get(other_page).content.decode()
    assert committee.post(other_back).status_code == 403
    other.refresh_from_db()
    assert other.published_at is not None
