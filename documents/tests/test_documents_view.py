"""The documents view: tabs, the deadline bar, inline cells, the league prompts."""

import datetime
import re
from urllib.parse import quote

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import Document
from documents.tests.factories import (
    add_document,
    add_url,
    document_of,
    editor_data,
    seed_item,
    seed_standard,
    tournament_type,
)
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory(
        timezone="Europe/Berlin",
        start_date=datetime.date(2026, 11, 7),
        end_date=datetime.date(2026, 11, 8),
    )
    return tournament, LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")


world = module_world(build)


@pytest.fixture
def tournament(world):
    return world[0]


@pytest.fixture
def league(world):
    return world[1]


def _bar(tournament, items, **extra):
    data = {
        "action": "bulk_deadline",
        "date": "2026-10-24",
        "time": "23:59",
        "zone": "aoe",
        "items": items,
    }
    return data | extra


def test_the_hub_has_its_tabs_cards_and_prompts_and_refuses_unknown_actions(
    client, tournament, league, host, hub_url
):
    html = client.get(hub_url).content.decode()
    last = -1
    for label in ("Documents", "Templates"):
        at = html.index(f">{label}</a>")
        assert at > last
        last = at
    assert 'class="page-tabs' in html and "Mail texts" not in html and "Shared files" not in html
    types = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    assert client.get(types).status_code == 200

    assert client.post(hub_url, {"action": "no_such_action"}).status_code == 404
    assert client.post(hub_url, {}).status_code == 404

    # An empty league offers the standard types to add.
    assert "Use the standard items" not in html
    assert 'aria-label="Add a document to SE"' in html
    # Only the tournament's own types are offered; nothing is copied into it by itself.
    assert "From template:" not in html
    for key in ("tdp", "poster", "community_award"):
        tournament_type(tournament, key)
    html = client.get(hub_url).content.decode()
    assert "From template: Team description paper" in html and "From template: Poster" in html
    assert html.count("From template: Community award vote") == 1

    second = LeagueFactory(tournament=tournament, abbrev="SF", league_type="soccer")
    html = client.get(hub_url).content.decode()
    for lg in (league, second):
        assert f'-title">{lg.abbrev} ' in html
    assert html.count('<details class="panel card-block"') == 2
    assert all(f'data-remember-key="league-{lg.pk}"' in html for lg in (league, second))

    # A document without a rubric needs no reviewers: the hub says what the to-do list says.
    add_document(league, None, "Plain")
    html = client.get(hub_url).content.decode()
    assert "1 document in SE has no deadline" in html
    assert "reviewers" not in html.split("SE has no")[0].split("1 document in")[-1]
    assert "but no reviewers" not in html and "No reviewers" not in html

    def queries():
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(hub_url).status_code == 200
        return len(ctx)

    for lg in (league, second):
        seed_item(lg, "poster")
    few = queries()
    for lg in (league, second):
        seed_item(lg, "tdp")
        seed_item(lg, "video")
    assert queries() == few, "the hub's query count does not grow with the documents"


def test_the_hub_rows_inline_cells_and_deadline_bar_on_a_seeded_league(
    client, tournament, league, host, hub_url
):
    """One league with the three standard documents, worked through the row cells and the bar:
    slow because the facets share the league and the deadlines each step sets."""
    seed_standard(league)
    html = client.get(hub_url).content.decode()
    poster = document_of(league, "poster")
    edit = reverse(
        "documents:settings", kwargs={"slug": tournament.slug, "abbrev": "SE", "pk": poster.pk}
    )
    assert f'href="{edit}?next={quote(hub_url)}">Edit</a>' in html
    assert ">Settings</a>" not in html
    assert 'type="date" name="date"' in html and '<option value="">No deadline' not in html
    assert "No deadline &middot; tick the row and use the bar above" in html
    assert "2 documents in SE have no deadline" not in html
    assert "3 documents in SE have no deadline" in html
    assert client.get(edit).status_code == 200
    assert (
        "SE has documents to review but no reviewers" in html
        and "Links not sent" not in html
        and "<details" in html
    )
    assert re.search(r'<details class="panel card-block"[^>]* open>', html)

    video = document_of(league, "video")
    client.post(hub_url, {"action": "set_requirement", "item": video.pk, "requirement": "off"})
    video.refresh_from_db()
    assert video.requirement == "off"
    html = client.get(hub_url).content.decode()
    assert html.count('data-label="Points" class="muted">&mdash;') == 1
    bad = {"action": "set_requirement", "item": video.pk, "requirement": "x"}
    assert client.post(hub_url, bad).status_code == 404
    assert Document.objects.filter(league=league).count() == 3, "off keeps the row"

    ids = [str(c.pk) for c in Document.objects.filter(league=league)]
    for bad in (
        _bar(tournament, []),
        _bar(tournament, ids, date=""),
        _bar(tournament, ids, zone="Not/AZone"),
    ):
        client.post(hub_url, bad)
    assert not Document.objects.filter(league=league, default_deadline__isnull=False).exists()

    client.post(hub_url, {"action": "set_deadline", "item": poster.pk, "date": "2026-11-06"})
    poster.refresh_from_db()
    assert poster.deadline_zone == "aoe" and poster.default_deadline == datetime.datetime(
        2026, 11, 7, 11, 59, tzinfo=datetime.UTC
    )
    client.post(hub_url, {"action": "set_deadline", "item": poster.pk, "date": "2026-11-07"})
    poster.refresh_from_db()
    assert poster.default_deadline == datetime.datetime(2026, 11, 8, 11, 59, tzinfo=datetime.UTC)
    client.post(hub_url, {"action": "set_deadline", "item": poster.pk, "date": ""})
    poster.refresh_from_db()
    assert poster.default_deadline is None

    rows = list(Document.objects.filter(league=league))
    ticked = [str(c.pk) for c in rows[:2]]
    response = client.post(hub_url, _bar(tournament, ticked))
    assert response.status_code == 302
    for config in Document.objects.filter(pk__in=ticked):
        assert config.default_deadline == datetime.datetime(
            2026, 10, 25, 11, 59, tzinfo=datetime.UTC
        )
        assert config.deadline_zone == "aoe"
    assert Document.objects.get(pk=rows[2].pk).default_deadline is None
    client.post(
        hub_url,
        _bar(tournament, ticked[:1], zone="Europe/Berlin", date="2026-11-07", confirmed="1"),
    )
    first = Document.objects.get(pk=ticked[0])
    assert first.deadline_zone == "" and first.default_deadline == datetime.datetime(
        2026, 11, 7, 22, 59, tzinfo=datetime.UTC
    )

    # The same moment in another zone still asks: the zone changes the time teams see.
    for change, day, zone in (
        ({"date": "2026-11-07"}, 8, "aoe"),  # 23:59 AoE is the 8th in UTC
        ({"date": "2026-10-25", "time": "11:59", "zone": "UTC"}, 25, "UTC"),
    ):
        Document.objects.filter(league=league).update(default_deadline=None, deadline_zone="")
        client.post(hub_url, _bar(tournament, ids[:2]))
        page = client.post(hub_url, _bar(tournament, ids, **change))
        html = page.content.decode()
        assert page.status_code == 200 and "Replaces 2 deadlines" in html
        assert "Keep existing deadlines (2)" in html
        assert Document.objects.get(pk=ids[0]).default_deadline.day == 25  # nothing changed yet
        client.post(hub_url, _bar(tournament, ids, **change, confirmed="1", keep_existing="1"))
        assert Document.objects.get(pk=ids[0]).deadline_zone == "aoe"
        assert Document.objects.get(pk=ids[2]).default_deadline is not None  # the row without one
        client.post(hub_url, _bar(tournament, ids, **change, confirmed="1"))
        rows = Document.objects.filter(league=league)
        assert {(c.default_deadline.day, c.deadline_zone) for c in rows} == {(day, zone)}

    give_permission(UserFactory(), tournament, "soccer.reviewer")
    TeamFactory(league=league)
    html = client.get(hub_url).content.decode()
    assert "No deadline" not in html.split("Deadline</th>")[1].split("</table>")[0].replace(
        "No deadline &middot;", ""
    )
    assert "but no reviewers" not in html and "Hand-in links not sent yet" not in html


def test_the_bar_sets_and_clears_a_league_default_that_a_new_document_can_override(
    client, tournament, league, host, hub_url
):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    url = add_url(rescue, name="Poster")
    assert client.get(url).context["form"]["default_deadline"].value() is None
    client.post(
        hub_url, _bar(tournament, [], defaults=[rescue.pk], time="18:30", zone="Asia/Tokyo")
    )
    assert not Document.objects.filter(league=rescue).exists()
    data = editor_data(client.get(url))
    assert data["default_deadline"] == datetime.datetime(2026, 10, 24, 18, 30)
    assert data["deadline_zone"] == "Asia/Tokyo"
    assert client.post(url, data | {"default_deadline": ""}).status_code == 302
    assert Document.objects.get(league=rescue).default_deadline is None
    league.refresh_from_db()
    assert league.document_deadline is None

    template = tournament_type(tournament, "video")
    client.post(hub_url, _bar(tournament, [], defaults=[league.pk]))
    url = add_url(league, type=template.pk)
    assert client.post(url, editor_data(client.get(url))).status_code == 302
    document = Document.objects.get(league=league)
    assert document.deadline_zone == "aoe"
    change = _bar(tournament, [], defaults=[league.pk], date="2026-11-07")
    page = client.post(hub_url, change)
    assert page.status_code == 200 and page.context["defaults"] == [league]
    league.refresh_from_db()
    assert league.document_deadline == document.default_deadline
    client.post(hub_url, change | {"confirmed": "1"})
    league.refresh_from_db()
    assert league.document_deadline != document.default_deadline
    client.post(hub_url, {"action": "clear_default", "league": league.pk})
    league.refresh_from_db()
    document.refresh_from_db()
    assert league.document_deadline is None and league.document_deadline_zone == ""
    assert document.default_deadline == datetime.datetime(2026, 10, 25, 11, 59, tzinfo=datetime.UTC)
