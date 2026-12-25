"""The setup wizard (#310, redesigned 2026-11-04): a bar on the normal pages, with the state on
the tournament. Covers the bar, Continue / Back / Skip, the warnings, the league walk, the date
range inputs, the dashboard banner and the sidebar badge."""

import pytest
from django.urls import reverse

from core.models import League
from core.roles import ROLES
from core.setup import wizard
from core.setup.apply_template import apply_template
from core.tests.factories import LeagueFactory
from tests.helpers import unchanged_post

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _move(client, tournament, action, **data):
    return client.post(_url("setup_move", tournament), {"action": action, **data})


def _fresh(tournament):
    tournament.refresh_from_db()
    return tournament


@pytest.fixture
def started(tournament):
    """A tournament with a wizard, at the Leagues step, as the create page leaves it."""
    apply_template(tournament)
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position("leagues"))
    return tournament


def _two_leagues(tournament):
    return [
        LeagueFactory(tournament=tournament, abbrev="RL", name="Rescue Line", order=1),
        LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision", order=2),
    ]


# -- the bar, the banner, the badge and the to-dos ---------------------------------------------------


def test_the_bar_the_banner_and_the_badge_follow_the_wizard_state(client_for, host_client, started):
    # The dashboard: banner, every step a to-do, and no older checklist (SETUP-6).
    """Slow: a started wizard walked through every state, with about 25 page loads."""

    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Setup wizard incomplete" in html
    assert "11 setup steps still open" in html  # every step is a to-do
    assert "Get set up" not in html  # the older checklist gives way to the wizard
    assert "Setup wizard, step 2: Leagues" in html
    # The bar on a step page: progress and the next step.
    html = host_client.get(_url("league_select", started)).content.decode()
    assert "data-wizard-bar" in html
    assert "Step 2 of 12: Leagues" in html
    assert "Continue to League settings" in html
    assert html.count('<button type="submit" class="wizard-pill') == 12
    assert "wizard-pill done" in html  # Basics
    # On another page the bar says so, and the sidebar badge counts the open steps.
    html = host_client.get(_url("team_list_all", started)).content.decode()
    assert "this page is not part of the setup wizard" in html
    assert "Go back to Setup Wizard" in html  # WZ-04 a
    assert "Continue to" not in html
    assert 'class="side-badge"' in html and ">11</span>" in html
    # Only hosts see the bar, the badge and the item.
    html = client_for("scorer").get(_url("team_list_all", started)).content.decode()
    assert "data-wizard-bar" not in html
    assert "Setup wizard" not in html and "side-badge" not in html
    # The old addresses redirect into the wizard steps.
    _two_leagues(started)
    expected = {
        "setup_leagues": _url("league_select", started),
        "setup_days": _url("calendar", started),
        "setup_venue": _url("locations", started),
        "setup_plans": _url("stage_series", started),
        "setup_people": _url("join_links", started),
        "setup_review": _url("dashboard", started) + "#todo",
        "setup": _url("dashboard", started) + "#todo",
    }
    for name, target in expected.items():
        response = host_client.get(_url(name, started))
        assert response.status_code == 302 and response["Location"] == target, name

    # A skipped step stays open: in the to-do list, the banner and the badge.
    wizard.mark(_fresh(started), "teams", wizard.SKIPPED)
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Setup wizard, step 5: Teams" in html and "You skipped this step." in html
    for key in wizard.KEYS:
        wizard.mark(_fresh(started), key, wizard.SKIPPED if key != "basics" else wizard.DONE)
    # A skipped step stays open in the to-do list, so it stays in the banner (V5-12).
    assert "Setup wizard incomplete" in host_client.get(_url("dashboard", started)).content.decode()
    # Closing the bar leaves the banner.
    _move(host_client, started, "close")
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "data-wizard-bar" not in html and "Setup wizard incomplete" in html
    for key in wizard.KEYS:
        wizard.mark(_fresh(started), key, wizard.DONE)
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Setup wizard incomplete" not in html


def test_a_tournament_without_a_wizard_has_no_bar_banner_or_badge_until_it_is_opened(
    host_client, tournament
):
    """Slow: opens, closes and reopens the wizard with a page load at each state."""

    html = host_client.get(_url("dashboard", tournament)).content.decode()
    assert "data-wizard-bar" not in html
    assert "Setup wizard incomplete" not in html and "Get set up" not in html
    html = host_client.get(_url("team_list_all", tournament)).content.decode()
    assert "side-badge" not in html and "Setup wizard" in html

    assert not wizard.enabled(tournament)
    response = _move(host_client, tournament, "open")
    assert response["Location"] == _url("edit", tournament)
    assert wizard.enabled(_fresh(tournament))
    assert "data-wizard-bar" in host_client.get(_url("edit", tournament)).content.decode()
    # Without a template, nothing is preticked on any step.
    wizard.go(tournament, wizard.Position("leagues"))
    rows = host_client.get(_url("league_select", tournament)).context["rows"]
    assert not any(row.checked for row in rows)
    _move(host_client, tournament, "close", next=_url("edit", tournament))
    assert _fresh(tournament).setup_wizard["closed"] is True
    assert not wizard.bar_open(tournament)
    _move(host_client, tournament, "open")
    assert wizard.bar_open(_fresh(tournament))


# -- continue, back, skip -------------------------------------------------------------------------


def test_back_skip_and_continue_move_the_cursor_and_skipping_never_blocks(host_client, started):
    # Back goes to the step before and changes nothing else.
    """Slow: about 20 wizard moves, ten of them skips."""

    response = _move(host_client, started, "back", step="leagues")
    assert response["Location"] == _url("edit", started)
    state = _fresh(started).setup_wizard
    assert state["current"] == "basics"
    assert state["steps"] == {"basics": "done"}
    assert [s.key for s, _ in wizard.blockers(started, "stages", league_count=0)] == ["leagues"]
    assert wizard.blockers(started, "teams", league_count=0) == []
    wizard.mark(started, "leagues", wizard.SKIPPED)
    assert [s.key for s, _ in wizard.blockers(started, "stages", league_count=2)] == ["leagues"]
    # There is no review step, and a stored review key is ignored.
    assert "review" not in wizard.KEYS
    assert wizard.LAST == "modules"
    wizard.mark(started, "review", wizard.DONE)
    assert wizard.open_count(started) == len(wizard.STEPS) - 1  # only Basics is done

    # Skip marks the step skipped and moves on.
    wizard.go(_fresh(started), wizard.Position("leagues"))
    _move(host_client, started, "skip", step="leagues")
    state = _fresh(started).setup_wizard
    assert state["steps"]["leagues"] == "skipped" and state["current"] == "lset"
    # Continue marks it done and opens the next page; no leagues yet: the dashboard lets the host
    # choose leagues or continue.
    wizard.go(_fresh(started), wizard.Position("leagues"))
    response = _move(host_client, started, "continue", step="leagues")
    assert response.status_code == 302
    state = _fresh(started).setup_wizard
    assert state["steps"]["leagues"] == "done" and state["current"] == "lset"
    assert response["Location"] == _url("dashboard", started)
    assert "data-wizard-continue" in host_client.get(response["Location"]).content.decode()
    assert _move(host_client, started, "explode").status_code == 404
    assert _move(host_client, started, "go", key="nope").status_code == 404

    # Skipping never blocks the next step.
    wizard.go(_fresh(started), wizard.Position("leagues"))
    for _ in range(10):
        response = _move(host_client, started, "skip", step=_fresh(started).setup_wizard["current"])
        assert response.status_code == 302
    assert wizard.position(_fresh(started)).step == wizard.LAST
    assert set(_fresh(started).setup_wizard["steps"]) - {"review"} == {
        step.key for step in wizard.STEPS if step.key != wizard.LAST
    }
    # The last step finishes setup and lands on the dashboard to-dos.
    html = host_client.get(_url("setup_modules", started)).content.decode()
    assert "Finish setup" in html
    response = _move(host_client, started, "finish")
    assert response["Location"] == _url("dashboard", started) + "#todo"
    state = _fresh(started).setup_wizard
    assert state["closed"] and state["steps"][wizard.LAST] == "done"


# -- the league walk (S5) ---------------------------------------------------------------------


def test_the_league_walk_goes_through_each_league_and_saving_goes_on(host_client, started):
    """Slow: walks two leagues and posts their settings forms."""

    rl, _sv = _two_leagues(started)
    # A move from a page the cursor left does not move again: "Save and continue" saves the page
    # first, and when the save already went on, Continue only follows the cursor.
    wizard.go(started, wizard.Position("lset", "SV"))
    response = _move(host_client, started, "continue", step="lset", league="RL")
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
    assert _fresh(started).setup_wizard["current"] == "lset"
    assert "lset" not in _fresh(started).setup_wizard["steps"]

    wizard.go(_fresh(started), wizard.Position("leagues"))
    response = _move(host_client, started, "continue", step="leagues")
    assert response["Location"] == _url("league_edit", started, abbrev="RL")
    html = host_client.get(response["Location"]).content.decode()
    assert "Step 3 of 12: League settings (RL)" in html
    assert "Continue to League settings (SV)" in html
    response = _move(host_client, started, "continue", step="lset", league="RL")
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
    assert "lset" not in _fresh(started).setup_wizard["steps"]
    response = _move(host_client, started, "continue", step="lset", league="SV")
    assert response["Location"] == _url("locations", started)
    assert _fresh(started).setup_wizard["steps"]["lset"] == "done"

    # Saving a league in the walk goes on to the next league.
    wizard.go(_fresh(started), wizard.Position("lset", "RL"))
    form = host_client.get(_url("league_edit", started, abbrev="RL")).context["form"]
    data = unchanged_post(form)
    data["name"] = "Rescue Line One"
    data["points_win"], data["points_draw"], data["points_loss"] = 3, 1, 0
    response = host_client.post(_url("league_edit", started, abbrev="RL"), data)
    assert response.status_code == 302, getattr(response, "context", None)
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
    rl.refresh_from_db()
    assert rl.name == "Rescue Line One"
    assert _fresh(started).setup_wizard["league"] == "SV"

    # Outside the walk it behaves as before.
    wizard.go(_fresh(started), wizard.Position("tables"))
    form = host_client.get(_url("league_edit", started, abbrev="RL")).context["form"]
    data = unchanged_post(form)
    data["points_win"], data["points_draw"], data["points_loss"] = 3, 1, 0
    response = host_client.post(_url("league_edit", started, abbrev="RL"), data)
    assert response["Location"] == _url("league_detail", started, abbrev="RL")

    # A deleted league does not strand the cursor.
    wizard.go(_fresh(started), wizard.Position("lset", "RL"))
    League.objects.filter(pk=rl.pk).delete()
    assert host_client.get(_url("dashboard", started)).status_code == 200
    response = _move(host_client, started, "go", key="lset")
    assert response["Location"] == _url("league_edit", started, abbrev="SV")


@pytest.mark.sweep
def test_the_leagues_step_preticks_and_a_new_league_carries_on_only_inside_the_wizard(
    host_client, started
):
    """Slow: saves the picker and creates leagues inside and outside the step."""

    response = host_client.get(_url("league_select", started))
    rows = {row.entry.abbrev: row for row in response.context["rows"]}
    assert {a for a, r in rows.items() if r.checked} == {"SIR", "SV", "SESK", "SEIR"}
    assert not rows["RL"].checked and rows["ONSTAGE"].disabled
    assert b"data-wizard-unsaved" in response.content
    assert [r.entry.abbrev for r in response.context["rows"]][:8] == [
        "RL",
        "RLE",
        "RM",
        "RME",
        "RSIM",
        "ONSTAGE",
        "ONSTAGEE",
        "SIR",
    ]
    response = host_client.post(_url("league_select", started), {"leagues": ["RM", "SIR", "SV"]})
    assert list(started.leagues.order_by("order").values_list("abbrev", flat=True)) == [
        "RM",
        "SIR",
        "SV",
    ]
    assert response["Location"] == _url("league_edit", started, abbrev="RM")
    assert _fresh(started).setup_wizard["steps"]["leagues"] == "done"
    League.objects.filter(tournament=started).delete()  # back to a tournament with no leagues yet

    # W-14: saving Add league on the Leagues step goes on like Continue does.
    def new_league(abbrev):
        data = {
            "name": f"Infrared {abbrev}",
            "abbrev": abbrev,
            "league_type": "soccer",
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "bye_home_goals": 10,
        }
        response = host_client.post(_url("league_create", started), data)
        assert response.status_code == 302, getattr(response, "context", None)
        return response

    wizard.go(_fresh(started), wizard.Position("leagues"))
    assert new_league("IR")["Location"] == _url("league_edit", started, abbrev="IR")
    state = _fresh(started).setup_wizard
    assert state["current"] == "lset" and state["steps"]["leagues"] == "done"
    # Outside the wizard step it goes to the league page.
    wizard.go(_fresh(started), wizard.Position("tables"))
    assert new_league("IX")["Location"] == _url("league_detail", started, abbrev="IX")
    assert _fresh(started).setup_wizard["current"] == "tables"


# -- warnings, never blocks (S15, S25) ---------------------------------------------------------------


@pytest.mark.sweep
def test_a_step_that_needs_leagues_warns_and_stays_usable(host_client, started):
    """Slow: loads the same step in three states."""

    html = host_client.get(_url("stage_series", started)).content.decode()
    assert "no league is ticked" in html
    _two_leagues(started)
    assert "wizard-warning" not in host_client.get(_url("stage_series", started)).content.decode()
    _move(host_client, started, "skip", step="leagues")
    response = host_client.get(_url("stage_series", started))
    html = response.content.decode()
    assert response.status_code == 200
    assert "wizard-warning" in html
    assert "was skipped" in html
    assert f'href="{_url("league_select", started)}"' in html


# -- the basics -------------------------------------------------------------------------------------


@pytest.mark.sweep
def test_the_basics_accept_any_length_and_creating_a_tournament_starts_the_wizard(
    tournament, host_client, started, region_admin
):
    """Slow: saves the basics form and creates a tournament from a template."""

    wizard.go(started, wizard.Position("basics"))
    form = host_client.get(_url("edit", started)).context["form"]
    data = unchanged_post(form)
    data["start_date"] = "2027-11-13"
    data["end_date"] = "2027-11-19"
    data["timezone"] = started.timezone
    response = host_client.post(_url("edit", started), data)
    assert response.status_code == 302, (
        getattr(response, "context", {}) and response.context["form"].errors
    )
    assert response["Location"] == _url("edit", started), "saving in the wizard stays on the step"
    started.refresh_from_db()
    assert (started.end_date - started.start_date).days == 6

    host_client.force_login(region_admin)
    response = host_client.post(
        reverse("core:tournament_create"),
        {
            "name": "Wizard Open",
            "slug": "wizard-open",
            "region": tournament.region,
            "start_date": "2027-11-13",
            "end_date": "2027-11-15",
            "timezone": "Europe/Berlin",
            "start_from": "rcj-standard",
            "default_roles": ["soccer.inspector"],
        },
    )
    assert response.status_code == 302, (
        getattr(response, "context", {}) and response.context["form"].errors
    )
    from core.models import Tournament

    t = Tournament.objects.get(slug="wizard-open")
    assert response["Location"] == _url("league_select", t)
    state = t.setup_wizard
    assert state["enabled"] and state["current"] == "leagues"
    assert state["steps"] == {"basics": "done"}
    # A created tournament has the built-in roles, and the ticked ones are the defaults.
    assert sorted(t.roles.exclude(permission="").values_list("permission", flat=True)) == sorted(
        ROLES
    )
    assert list(t.roles.filter(is_referee=True).values_list("name", "permission")) == [
        ("Soccer: Referee", "")
    ]
    assert set(t.default_roles.values_list("permission", flat=True)) == {"soccer.inspector"}
