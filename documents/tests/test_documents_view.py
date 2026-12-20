"""The documents view: tabs, the deadline bar, inline cells, the league prompts."""

import datetime
import re
from urllib.parse import quote

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from documents.models import Document
from documents.tests.factories import (
    add_url,
    document_of,
    editor_data,
    seed_standard,
    tournament_type,
)
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory(
        timezone="Europe/Berlin",
        start_date=datetime.date(2026, 11, 7),
        end_date=datetime.date(2026, 11, 8),
    )


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")


def _bar(tournament, items, **extra):
    data = {
        "action": "bulk_deadline",
        "date": "2026-10-24",
        "time": "23:59",
        "zone": "aoe",
        "items": items,
    }
    return data | extra


def test_the_tab_bar_has_the_tabs_that_exist(client, tournament, league, host, hub_url):
    html = client.get(hub_url).content.decode()
    last = -1
    for label in ("Documents", "Templates"):
        at = html.index(f">{label}</a>")
        assert at > last
        last = at
    assert 'class="page-tabs' in html and "Mail texts" not in html and "Shared files" not in html
    assert (
        client.get(
            reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
        ).status_code
        == 200
    )


def test_hub_league_cards_are_collapsible(client, tournament, league, host, hub_url):
    second = LeagueFactory(tournament=tournament, abbrev="SF", league_type="soccer")
    html = client.get(hub_url).content.decode()
    for lg in (league, second):
        assert f'-title">{lg.abbrev} ' in html
    assert html.count('<details class="panel card-block"') == 2
    assert all(f'data-remember-key="league-{lg.pk}"' in html for lg in (league, second))


def test_an_empty_league_offers_the_standard_types_to_add(
    client, tournament, league, host, hub_url
):
    html = client.get(hub_url).content.decode()
    assert "Use the standard items" not in html
    assert 'aria-label="Add a document to SE"' in html
    # Only the tournament's own types are offered; nothing is copied into it by itself.
    assert "From template:" not in html
    for key in ("tdp", "poster", "community_award"):
        tournament_type(tournament, key)
    html = client.get(hub_url).content.decode()
    assert "From template: Team description paper" in html and "From template: Poster" in html
    assert html.count("From template: Community award vote") == 1


def test_a_row_has_an_edit_button_to_the_existing_item_page_and_a_date_field(
    client, tournament, league, host, hub_url
):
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


def test_the_requirement_is_set_inline_and_off_keeps_the_row(
    client, tournament, league, host, hub_url
):
    seed_standard(league)
    video = document_of(league, "video")
    client.post(hub_url, {"action": "set_requirement", "item": video.pk, "requirement": "off"})
    video.refresh_from_db()
    assert video.requirement == "off"
    html = client.get(hub_url).content.decode()
    assert html.count('data-label="Points" class="muted">&mdash;') == 1
    assert (
        client.post(
            hub_url, {"action": "set_requirement", "item": video.pk, "requirement": "x"}
        ).status_code
        == 404
    )
    assert Document.objects.filter(league=league).count() == 3


def test_an_unknown_hub_action_is_refused_not_ignored(client, tournament, league, host, hub_url):
    assert client.post(hub_url, {"action": "no_such_action"}).status_code == 404
    assert client.post(hub_url, {}).status_code == 404


def test_the_bar_sets_one_deadline_on_the_ticked_rows_in_the_chosen_zone(
    client, tournament, league, host, hub_url
):
    seed_standard(league)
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


def test_the_bar_can_start_an_empty_league_and_the_new_document_can_override_it(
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


def test_replacing_then_clearing_a_default_leaves_documents_alone(
    client, tournament, league, host, hub_url
):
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


# The same moment in another zone still asks: the zone changes the time teams see.
@pytest.mark.parametrize(
    ("change", "day", "zone"),
    [
        ({"date": "2026-11-07"}, 8, "aoe"),  # 23:59 AoE is the 8th in UTC
        ({"date": "2026-10-25", "time": "11:59", "zone": "UTC"}, 25, "UTC"),
    ],
)
def test_replacing_a_deadline_asks_first_and_keep_leaves_those_rows(
    client, tournament, league, host, hub_url, change, day, zone
):
    seed_standard(league)
    rows = list(Document.objects.filter(league=league))
    ids = [str(c.pk) for c in rows]
    client.post(hub_url, _bar(tournament, ids[:2]))
    page = client.post(hub_url, _bar(tournament, ids, **change))
    html = page.content.decode()
    assert page.status_code == 200 and "Replaces 2 deadlines" in html
    assert "Keep existing deadlines (2)" in html
    assert Document.objects.get(pk=ids[0]).default_deadline.day == 25  # nothing changed yet
    client.post(hub_url, _bar(tournament, ids, **change, confirmed="1", keep_existing="1"))
    assert Document.objects.get(pk=ids[0]).deadline_zone == "aoe"
    assert (
        Document.objects.get(pk=ids[2]).default_deadline is not None
    )  # the row without one got it
    client.post(hub_url, _bar(tournament, ids, **change, confirmed="1"))
    rows = Document.objects.filter(league=league)
    assert {(c.default_deadline.day, c.deadline_zone) for c in rows} == {(day, zone)}


def test_the_bar_refuses_nothing_ticked_a_bad_date_and_an_unknown_zone(
    client, tournament, league, host, hub_url
):
    seed_standard(league)
    ids = [str(c.pk) for c in Document.objects.filter(league=league)]
    for bad in (
        _bar(tournament, []),
        _bar(tournament, ids, date=""),
        _bar(tournament, ids, zone="Not/AZone"),
    ):
        client.post(hub_url, bad)
    assert not Document.objects.filter(league=league, default_deadline__isnull=False).exists()


def test_the_inline_date_keeps_the_time_and_zone_and_blank_clears_it(
    client, tournament, league, host, hub_url
):
    seed_standard(league)
    poster = document_of(league, "poster")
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


def test_a_finished_league_collapses_to_its_line_and_prompts_name_what_is_missing(
    client, tournament, league, host, hub_url
):

    seed_standard(league)
    html = client.get(hub_url).content.decode()
    assert (
        "SE has documents to review but no reviewers" in html
        and "Links not sent" not in html
        and "<details" in html
    )
    assert re.search(r'<details class="panel card-block"[^>]* open>', html)
    ids = [str(c.pk) for c in Document.objects.filter(league=league)]
    client.post(hub_url, _bar(tournament, ids))
    give_permission(UserFactory(), tournament, "soccer.reviewer")

    from core.tests.factories import TeamFactory

    TeamFactory(league=league)
    html = client.get(hub_url).content.decode()
    assert "No deadline" not in html.split("Deadline</th>")[1].split("</table>")[0].replace(
        "No deadline &middot;", ""
    )
    assert "but no reviewers" not in html and "Hand-in links not sent yet" not in html


def test_the_hub_query_count_does_not_grow_with_the_documents(client, tournament, host, hub_url):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from documents.tests.factories import seed_item

    leagues = [
        LeagueFactory(tournament=tournament, abbrev=abbrev, league_type="soccer")
        for abbrev in ("SE", "SF")
    ]
    for league in leagues:
        seed_item(league, "poster")

    def queries():
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(hub_url).status_code == 200
        return len(ctx)

    few = queries()
    for league in leagues:
        seed_item(league, "tdp")
        seed_item(league, "video")
    assert queries() == few


def test_the_hub_prompts_follow_the_to_do_rules(client, tournament, league, host, hub_url):
    from documents.tests.factories import add_document

    # A document without a rubric needs no reviewers: the hub says what the to-do list says.
    add_document(league, None, "Plain")
    html = client.get(hub_url).content.decode()
    assert "1 document in SE has no deadline" in html
    assert "reviewers" not in html.split("SE has no")[0].split("1 document in")[-1]
    assert "but no reviewers" not in html and "No reviewers" not in html


def test_the_hub_bar_and_the_editor_share_the_deadline_shortcuts_and_the_past_warning(
    client, tournament, league, host, hub_url
):
    seed_standard(league)
    hub = client.get(hub_url).content.decode()
    poster = Document.objects.filter(league=league).first()
    editor = client.get(
        reverse(
            "documents:settings",
            kwargs={"slug": tournament.slug, "abbrev": "SE", "pk": poster.pk},
        )
    ).content.decode()
    for html in (hub, editor):
        # The tournament's first day (7 Nov 2026) has gone by: both say so, in one markup.
        assert 'data-deadline-shortcut="first_day"' in html
        assert "First day of the tournament (already past)" in html
        assert "A shortcut marked" in html
        assert "onclick" not in html.split("deadline-shortcuts")[1].split("</div>")[0]
        assert "js/deadline_shortcuts.js" in html
    assert 'data-zone-id="bar-zone" data-date-id="bar-date" data-time-id="bar-time"' in hub
    assert 'data-input-id="id_default_deadline"' in editor
    assert "data-shortcut=" not in hub
