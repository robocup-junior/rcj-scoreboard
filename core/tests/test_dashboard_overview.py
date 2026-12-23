"""D-W-29: the dashboard is an overview. Settings shortcuts point at their proper place."""

import datetime as dt
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import JoinLink, TodoDismissal, TournamentMembership
from core.publish.state import set_published
from core.scopes import StaffSnapshot
from core.setup.todo import tournament_todo
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    UserFactory,
    make_event_block,
)
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def host_client(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return client


def _dashboard(client, tournament):
    response = client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    return response.content.decode()


def test_the_host_dashboard_is_an_overview_with_shortcuts_to_their_proper_place(
    host_client, client_for, tournament
):
    """D-W-29. One tournament with a league, a join link, a catigoal feed, a match without a time
    and seven published events, read from the host's dashboard (one slow page), then its
    settings, delete and archive pages."""
    slug = tournament.slug
    tournament.external_ref = {"catigoal": {"slug": "RCJ-TEST"}}
    tournament.save(update_fields=["external_ref"])
    league = LeagueFactory(tournament=tournament, abbrev="NDQ", league_type="soccer")
    JoinLink.create_for(tournament, label="Helpers")
    stage = StageFactory(league=league)
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 1}})
    MatchFactory(stage=stage, external_ref={"catigoal": {"id": 2}})
    MatchFactory(stage=stage)  # a match without a time: a needed to-do
    day = (timezone.now() + dt.timedelta(days=2)).date()
    events = [
        make_event_block(
            tournament=tournament,
            kind="ceremony",
            name=f"Item {hour}",
            date=day,
            starts_at=dt.time(hour, 0),
            ends_at=dt.time(hour, 30),
        )
        for hour in range(8, 15)
    ]
    set_published(events, "publish")
    first = events[0]
    first.starts_at += dt.timedelta(hours=8)
    first.ends_at += dt.timedelta(hours=8)
    first.save(update_fields=["starts_at", "ends_at"])

    html = _dashboard(host_client, tournament)
    # Schedule, Calendar and Fields & rooms are in the sidebar; the dashboard repeats none of
    # them as a header button, and has no action buttons at the top at all.
    pages = {
        "Schedule": reverse("soccer:schedule", kwargs={"slug": slug}),
        "Calendar": reverse("tournament:calendar", kwargs={"slug": slug}),
        "Fields & rooms": reverse("tournament:locations", kwargs={"slug": slug}),
    }
    assert "main-head-actions" not in html
    for label, url in pages.items():
        assert f'class="btn" href="{url}">{label.replace("&", "&amp;")}</a>' not in html
    sidebar = html.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert f'href="{pages["Calendar"]}"' in sidebar
    assert f'href="{pages["Fields & rooms"]}"' in sidebar
    # Visibility is a shortcut to edit; archive and delete are not on the dashboard.
    edit = reverse("tournament:edit", kwargs={"slug": slug})
    assert "data-visibility-strip" in html and "Make public" in html
    assert f'href="{edit}">Edit settings</a>' in html
    archive = reverse("tournament:archive", kwargs={"slug": slug})
    delete = reverse("tournament:delete", kwargs={"slug": slug})
    assert archive not in html and delete not in html
    # The to-do card is open while something is needed, and has a real heading.
    todo = html.split('id="todo-dashboard"')[1]
    assert re.search(r'<details class="panel card-block" id="todo-all"[^>]*? open>', todo)
    assert "needed</span>" in todo.split("</summary>")[0]
    assert '<h2 class="panel-title" id="todo-all-title">' in html
    # The catigoal refresh says what it replaces.
    assert "Times, fields and teams of 2 imported matches that are still scheduled" in html
    assert "0 played or closed imported matches and 1 match added here are not touched" in html
    # The leagues card starts with the catalog or a custom league.
    panel = html.split('id="leagues-card"', 1)[1].split("</section>", 1)[0]
    for name in ("league_create", "league_select"):
        assert reverse(f"tournament:{name}", kwargs={"slug": slug}) in panel
    # The calendar card shows the first five events in published order.
    names = re.findall(r'<div class="event-name">([^<]+) <span', html)
    assert names == [f"Item {hour}" for hour in range(8, 13)]
    assert "2 more on the calendar." in html
    # One column: the tournament, then the leagues, then the work.
    committee = _dashboard(client_for("soccer.committee"), tournament)
    for page in (html, committee):
        assert 'class="dash-col"' in page and "dash-grid" not in page and "dash-side" not in page
        order = [
            page.index('id="tournament-facts"'),
            page.index('id="leagues-card"'),
            page.index('id="todo-dashboard"'),
            page.index('id="invite"'),  # a tool for the day: after the to-do cards
            page.index('id="next-events"'),
        ]
        assert order == sorted(order)

    # A to-do card with nothing needed is folded.
    grouped = tournament_todo(tournament, staff=StaffSnapshot(everything=True))
    items = [item for league_items in grouped.values() for item in league_items]
    needed = [item for item in items if item.required]
    assert needed and len(needed) < len(items)  # something optional stays
    for item in needed:  # dismissed: no longer open, so nothing needed is left
        TodoDismissal.objects.create(tournament=tournament, key=item.key)
    card = (
        _dashboard(host_client, tournament).split('id="todo-dashboard"')[1].split("</details>")[0]
    )
    opening = re.search(r'<details class="panel card-block" id="todo-all"[^>]*>', card).group(0)
    assert not opening.endswith(" open>")
    assert "needed</span>" not in card.split("</summary>")[0]

    # The publish table marks state for the replace warning.
    internal = MatchFactory(stage=StageFactory(league=league), visibility="internal")
    url = reverse(
        "soccer:stage_publish",
        kwargs={"slug": slug, "abbrev": league.abbrev, "pk": internal.stage.pk},
    )
    publish = host_client.get(url).content.decode()
    assert 'data-state="internal"' in publish and "data-label=" in publish

    # Settings: archive and delete are here, with real headings and no reset of the setup options.
    settings_html = host_client.get(
        reverse("tournament:edit", kwargs={"slug": slug})
    ).content.decode()
    assert f'href="{archive}"' in settings_html and f'href="{delete}"' in settings_html
    assert re.search(r'<h2 class="panel-title" id="settings-basics-title">Basics', settings_html)
    assert "data-setup-options" in settings_html and "data-opt-chip" in settings_html
    assert "Reset all setup options" not in settings_html and "data-opt-reset" not in settings_html
    # Delete and archive belong to settings: they cancel back to it.
    settings = reverse("tournament:edit", kwargs={"slug": slug})
    assert host_client.get(delete).context["cancel_url"] == settings
    page = host_client.get(archive).content.decode()
    assert re.search(rf'href="{re.escape(settings)}"[^>]*>Cancel<', page)
    sidebar = page.split("<aside", 1)[1].split("</aside>", 1)[0]
    assert re.search(rf'class="side-item active" href="{re.escape(settings)}"', sidebar)
