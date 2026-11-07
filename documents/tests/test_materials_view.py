"""P-M6': the materials view: tabs, the deadline bar, inline cells, the league prompts."""

import datetime

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from documents.models import Document
from documents.tests.factories import SITE_TYPE_NAMES, seed_standard, tournament_type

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


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _hub(tournament):
    return reverse("documents:hub", kwargs={"slug": tournament.slug})


def _bar(tournament, items, **extra):
    data = {
        "action": "bulk_deadline",
        "date": "2026-10-24",
        "time": "23:59",
        "zone": "aoe",
        "items": items,
    }
    return data | extra


def test_the_tabs_are_the_five_the_design_names(client, tournament, league, host):
    html = client.get(_hub(tournament)).content.decode()
    last = -1
    for label in ("Documents", "Hand-ins by team", "Mail texts", "Reviewers", "Shared files"):
        at = html.index(f">{label}</a>")
        assert at > last
        last = at
    assert "Mail texts</div>" not in html  # the texts moved off the hub
    for name in ("mail_texts", "reviewers", "submissions"):
        assert (
            client.get(reverse(f"documents:{name}", kwargs={"slug": tournament.slug})).status_code
            == 200
        )


def test_an_empty_league_offers_the_standard_types_to_add(client, tournament, league, host):
    html = client.get(_hub(tournament)).content.decode()
    assert "Use the standard items" not in html
    assert 'aria-label="Add a document to SE"' in html
    # Only the tournament's own types are offered; nothing is copied into it by itself.
    assert "From type:" not in html
    for key in ("tdp", "poster", "community_award"):
        tournament_type(tournament, key)
    html = client.get(_hub(tournament)).content.decode()
    assert "From type: Team description paper" in html and "From type: Poster" in html
    assert html.count("From type: Community award vote") == 1  # only "Everyone" offers it


def test_the_shared_files_page_carries_the_materials_tab_bar(client, tournament, league, host):
    url = reverse("cabinet:browse", kwargs={"slug": tournament.slug}) + "?sport=soccer"
    html = client.get(url).content.decode()
    assert 'aria-label="Documents"' in html
    for label in ("Documents", "Hand-ins by team", "Mail texts", "Reviewers", "Shared files"):
        assert label in html
    # The tab of the page itself is the active one.
    assert 'aria-current="page">Shared files</a>' in html


def test_every_sports_shared_files_page_carries_the_tab_bar(client, tournament, league, host):
    url = reverse("cabinet:browse", kwargs={"slug": tournament.slug})
    for query in ("", "?sport=rescue"):
        html = client.get(url + query).content.decode()
        assert 'aria-label="Documents"' in html


def test_a_row_has_an_edit_button_to_the_existing_item_page_and_a_date_field(
    client, tournament, league, host
):
    seed_standard(league, together=True)
    html = client.get(_hub(tournament)).content.decode()
    poster = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["poster"])
    edit = reverse(
        "documents:settings", kwargs={"slug": tournament.slug, "abbrev": "SE", "pk": poster.pk}
    )
    assert f'href="{edit}">Edit</a>' in html
    assert ">Settings</a>" not in html
    assert 'type="date" name="date"' in html and '<option value="">No deadline' not in html
    assert "No deadline &middot; tick the row and use the bar above" in html
    assert (
        "2 of 4 documents have no deadline" not in html
        and "4 of 4 documents have no deadline" in html
    )
    assert client.get(edit).status_code == 200


def test_the_requirement_is_set_inline_and_off_keeps_the_row(client, tournament, league, host):
    seed_standard(league, together=True)
    video = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["video"])
    client.post(
        _hub(tournament), {"action": "set_requirement", "item": video.pk, "requirement": "off"}
    )
    video.refresh_from_db()
    assert video.requirement == "off"
    html = client.get(_hub(tournament)).content.decode()
    assert html.count('data-label="Points" class="muted">&mdash;') == 1
    assert (
        client.post(
            _hub(tournament), {"action": "set_requirement", "item": video.pk, "requirement": "x"}
        ).status_code
        == 404
    )
    assert Document.objects.filter(league=league).count() == 4


def test_the_bar_sets_one_deadline_on_the_ticked_rows_in_the_chosen_zone(
    client, tournament, league, host
):
    seed_standard(league, together=True)
    rows = list(Document.objects.filter(league=league))
    ticked = [str(c.pk) for c in rows[:3]]
    response = client.post(_hub(tournament), _bar(tournament, ticked))
    assert response.status_code == 302
    for config in Document.objects.filter(pk__in=ticked):
        assert config.default_deadline == datetime.datetime(
            2026, 10, 25, 11, 59, tzinfo=datetime.UTC
        )
        assert config.deadline_zone == "aoe"
    assert Document.objects.get(pk=rows[3].pk).default_deadline is None
    client.post(
        _hub(tournament),
        _bar(tournament, ticked[:1], zone="Europe/Berlin", date="2026-11-07", confirmed="1"),
    )
    first = Document.objects.get(pk=ticked[0])
    assert first.deadline_zone == "" and first.default_deadline == datetime.datetime(
        2026, 11, 7, 22, 59, tzinfo=datetime.UTC
    )


def test_replacing_a_deadline_asks_first_and_keep_leaves_those_rows(
    client, tournament, league, host
):
    seed_standard(league, together=True)
    rows = list(Document.objects.filter(league=league))
    ids = [str(c.pk) for c in rows]
    client.post(_hub(tournament), _bar(tournament, ids[:2]))
    page = client.post(_hub(tournament), _bar(tournament, ids, date="2026-11-07"))
    html = page.content.decode()
    assert page.status_code == 200 and "Replaces 2 deadlines" in html
    assert "Keep rows that already have a deadline (2)" in html
    assert Document.objects.get(pk=ids[0]).default_deadline.day == 25  # nothing changed yet
    client.post(
        _hub(tournament), _bar(tournament, ids, date="2026-11-07", confirmed="1", keep_existing="1")
    )
    assert Document.objects.get(pk=ids[0]).default_deadline.day == 25
    assert (
        Document.objects.get(pk=ids[3]).default_deadline is not None
    )  # the row without one got it
    client.post(_hub(tournament), _bar(tournament, ids, date="2026-11-07", confirmed="1"))
    assert {c.default_deadline.day for c in Document.objects.filter(league=league)} == {
        8
    }  # 23:59 AoE is the 8th in UTC


def test_the_bar_refuses_nothing_ticked_a_bad_date_and_an_unknown_zone(
    client, tournament, league, host
):
    seed_standard(league, together=True)
    ids = [str(c.pk) for c in Document.objects.filter(league=league)]
    for bad in (
        _bar(tournament, []),
        _bar(tournament, ids, date=""),
        _bar(tournament, ids, zone="Not/AZone"),
    ):
        client.post(_hub(tournament), bad)
    assert not Document.objects.filter(league=league, default_deadline__isnull=False).exists()


def test_the_inline_date_keeps_the_time_and_zone_and_blank_clears_it(
    client, tournament, league, host
):
    seed_standard(league, together=True)
    poster = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["poster"])
    client.post(
        _hub(tournament), {"action": "set_deadline", "item": poster.pk, "date": "2026-11-06"}
    )
    poster.refresh_from_db()
    assert poster.deadline_zone == "aoe" and poster.default_deadline == datetime.datetime(
        2026, 11, 7, 11, 59, tzinfo=datetime.UTC
    )
    client.post(
        _hub(tournament), {"action": "set_deadline", "item": poster.pk, "date": "2026-11-07"}
    )
    poster.refresh_from_db()
    assert poster.default_deadline == datetime.datetime(2026, 11, 8, 11, 59, tzinfo=datetime.UTC)
    client.post(_hub(tournament), {"action": "set_deadline", "item": poster.pk, "date": ""})
    poster.refresh_from_db()
    assert poster.default_deadline is None


def test_a_finished_league_collapses_to_its_line_and_prompts_name_what_is_missing(
    client, tournament, league, host
):
    from core.tests.factories import StaffGrantFactory
    from documents.models import sync_reviewer_rows

    seed_standard(league, together=True)
    html = client.get(_hub(tournament)).content.decode()
    assert "No reviewers" in html and "Links not sent" in html and "<details" in html
    assert f'aria-labelledby="league-{league.pk}" open' in html
    ids = [str(c.pk) for c in Document.objects.filter(league=league)]
    client.post(_hub(tournament), _bar(tournament, ids))
    StaffGrantFactory(user=UserFactory(), tournament=tournament, role="soccer.reviewer")
    sync_reviewer_rows(tournament)
    from core.tests.factories import TeamFactory

    TeamFactory(league=league)
    html = client.get(_hub(tournament)).content.decode()
    assert "No deadline" not in html.split("Deadline</th>")[1].split("</table>")[0].replace(
        "No deadline &middot;", ""
    )
    assert "No reviewers" not in html and "Links not sent" in html  # one prompt left: the links


def test_the_to_do_counts_the_items_without_a_deadline(league):
    from core.scopes import StaffSnapshot
    from core.todo import TodoContext, league_todo

    seed_standard(league, together=True)

    def titles():
        ctx = TodoContext.load(
            league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
        )
        return [i.title for i in league_todo(league, ctx=ctx) if i.step == "item_deadline"]

    assert titles() == ["4 items in SE have no deadline"]
    video = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["video"])
    video.requirement = "off"
    video.save()
    assert titles() == ["3 items in SE have no deadline"]
    for config in Document.objects.filter(league=league):
        config.default_deadline = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
        config.save()
    assert titles() == []


def test_the_hub_query_count_does_not_grow_with_the_documents(client, tournament, host):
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
            assert client.get(_hub(tournament)).status_code == 200
        return len(ctx)

    few = queries()
    for league in leagues:
        seed_item(league, "tdp")
        seed_item(league, "video")
    assert queries() == few
