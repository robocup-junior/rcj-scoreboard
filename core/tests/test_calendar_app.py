"""The tournament calendar page: its data, the chip filters, the list view, the old URLs."""

import datetime
import re
import urllib.parse

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import PendingToast, TeamEvent
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at
from tests.helpers import calendar_world, event, page

pytestmark = pytest.mark.django_db

MIN25 = datetime.timedelta(minutes=25)


def league_pick(html):
    """``(ticked league ids, "Hide the other leagues" ticked)`` of the page's Leagues pick list."""
    tags = re.findall(r'<input[^>]*name="leagues"[^>]*>', html)
    picked = {int(re.search(r'value="(\d+)"', t).group(1)) for t in tags if " checked" in t}
    others = re.search(r"<input[^>]*data-league-others[^>]*>", html).group(0)
    return picked, " checked" in others


@pytest.fixture
def w(tournament, league, stage):
    return calendar_world(tournament, league, stage)


def _states(client, t, rows, **query):
    """``(html, {name: data-state})`` of the list view's rows for this query."""
    html = client.get(page(t, view="list", **query)).content.decode()
    found = {
        name: re.search(rf'data-item="{item}" data-state="(\w+)"', html).group(1)
        for name, item in rows.items()
    }
    return html, found


# --- the data and the page ------------------------------------------------------------------


# --- the filters and the list view ----------------------------------------------------------


def test_the_published_chips_grey_what_is_in_none_of_the_states_switched_on(host_client, w):
    # m1: published, changed since (its snapshot differs); m2: published as it is.
    w.m1.published_snapshot = {"start": None}
    w.m1.save()
    internal = MatchFactory(
        stage=w.m1.stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f1,
        scheduled_start=at(w.t, 10),
        duration=MIN25,
        visibility="internal",
    )
    draft = event(w.t, name="Draft", hour=11, published_at=None)
    rows = {
        "changed": f"match:{w.m1.pk}",
        "published": f"match:{w.m2.pk}",
        "internal": f"match:{internal.pk}",
        "draft": f"event:{draft.pk}",
        "live": f"event:{event(w.t, name='Live', hour=12).pk}",
    }

    def states(**query):
        html, found = _states(host_client, w.t, rows, **query)
        return found, set(re.findall(r'data-pub-chip="(\w+)" aria-pressed="true"', html))

    assert states(pub="not") == (
        {
            "changed": "grey",
            "published": "grey",
            "internal": "show",
            "draft": "show",
            "live": "grey",
        },
        {"not"},
    )
    assert states(pub="published,changed") == (
        {
            "changed": "show",
            "published": "show",
            "internal": "grey",
            "draft": "grey",
            "live": "show",
        },
        {"published", "changed"},
    )
    # "Review on the calendar" switches on what waits for Publish (the chips below are the ones
    # it switched on). The list's item links send people back to the calendar: ``?review=1&focus=...`` selects
    # and jumps once, so the way back carries the chips Review switched on, not Review itself.
    html = host_client.get(
        page(w.t, view="list", review=1, focus=f"event:{draft.pk}")
    ).content.decode()
    nexts = re.findall(r'\?next=([^"]+)"', html)
    assert nexts  # the item's link and "+ Add item"
    calendar = reverse("tournament:calendar", kwargs={"slug": w.t.slug})
    for back in nexts:
        assert urllib.parse.unquote(back) == f"{calendar}?view=list&pub=not,changed"


# --- the old URLs ---------------------------------------------------------------------------


def test_the_old_urls_open_the_calendar(host_client, tournament):
    from core.tests.factories import FieldFactory

    table = FieldFactory(tournament=tournament)
    gone = host_client.get(page(tournament, paint=f"field:{table.pk}")).content.decode()
    assert "cal-app" in gone and "cal-paintform" not in gone
    r = host_client.get(reverse("tournament:team_event_list", kwargs={"slug": tournament.slug}))
    assert r.status_code == 302 and r["Location"] == page(tournament, view="list")


# --- matches that are not on the grid --------------------------------------------------------


# --- Q6: drafts are for people who can edit the schedule ------------------------------------


# --- the page's toolbar: the grid's size and the paintable tables ----------------------------


def test_the_grid_size_is_kept_for_the_user(host_client, tournament):
    from core.tests.factories import FieldFactory

    url = reverse("tournament:calendar_grid_size", kwargs={"slug": tournament.slug})

    def grid():
        html = host_client.get(page(tournament)).content.decode()
        return html.split("data-calendar-host")[1].split(">")[0]

    assert "style=" not in grid()
    r = host_client.post(url, {"w": 900, "h": 520}, content_type="application/json")
    assert r.status_code == 200
    assert 'style="width:900px;height:520px;"' in grid()
    # Back to the default size: nothing is kept.
    host_client.post(url, {"w": None, "h": None}, content_type="application/json")
    assert "style=" not in grid()
    # Not a number of pixels (JSON's Infinity / NaN): refused, nothing kept.
    for raw in ('{"w": Infinity}', '{"h": NaN}'):
        assert host_client.post(url, raw, content_type="application/json").status_code == 400
    assert "style=" not in grid()

    # The Fields & rooms page keeps its own size.
    def venue():
        html = host_client.get(reverse("tournament:locations", kwargs={"slug": tournament.slug}))
        return html.content.decode().split("data-calendar-host")[1].split(">")[0]

    r = host_client.post(url + "?page=venue", {"h": 400}, content_type="application/json")
    assert r.status_code == 200
    assert 'style="height:400px;"' in venue()
    assert "style=" not in grid()  # the calendar keeps its own size
    bad = host_client.post(url + "?page=nope", {"h": 400}, content_type="application/json")
    assert bad.status_code == 400

    # The data tells the page which tables can be painted (W-11).
    table = FieldFactory(tournament=tournament)
    data = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    row = next(t for t in data["tables"] if t["id"] == table.pk)
    assert row["paintable"] is True and row["digest"]
    assert data["canPaint"] is True and data["urls"]["paint"]


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_a_refresh_skips_the_page_shell_and_leaves_a_toast_for_the_next_page(
    host_client, host, tournament
):
    """The fragments need no context processor. Those load the shell's nav and claim the user's
    pending toasts, which a refresh cannot show."""
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 10),
    )
    toast = PendingToast.objects.create(recipient=host, level="info", text="Export is ready")
    here = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})

    with CaptureQueriesContext(connection) as queries:
        reply = host_client.get(
            reverse("tournament:calendar_data", kwargs={"slug": tournament.slug}),
            {"by": "people", "view": "list", "next": here},
        ).json()

    assert not [q["sql"] for q in queries if "core_pendingtoast" in q["sql"]]
    toast.refresh_from_db()
    assert toast.delivered_at is None
    # The fragments still carry the row with its return URL, the days and the People filters.
    edit = reverse("tournament:team_event_edit", args=[tournament.slug, item.pk])
    assert f'href="{edit}?next={here}"' in reply["list_html"]
    assert 'data-label="Day"' in reply["day_html"] and "data-people-form" in reply["by_html"]
    pages = [host_client.get(here).content.decode() for _ in range(2)]
    assert [page.count("Export is ready") for page in pages] == [1, 0]
