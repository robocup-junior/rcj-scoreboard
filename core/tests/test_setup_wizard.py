"""The setup wizard (#310, redesigned 2026-11-04): a bar on the normal pages, with the state on
the tournament. Covers the bar, Continue / Back / Skip, the warnings, the league walk, the date
range inputs, the dashboard banner and the sidebar badge."""

import pytest
from django.urls import reverse

from core import setup_templates, wizard
from core.models import League
from core.setup_apply import apply_template
from core.tests.factories import LeagueFactory
from tests.helpers import assert_access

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
    apply_template(tournament, setup_templates.load("rcj-standard"))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    wizard.go(tournament, wizard.Position("leagues"))
    return tournament


def _two_leagues(tournament):
    return [
        LeagueFactory(tournament=tournament, abbrev="RL", name="Rescue Line", order=1),
        LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision", order=2),
    ]


# -- access and the old addresses -------------------------------------------------------------


def test_access(client_for, tournament):
    assert_access(client_for, _url("setup", tournament), anon=404, viewer=403, scorer=403, host=302)
    for name in ("setup_leagues", "setup_days", "setup_venue", "setup_plans", "setup_people"):
        assert_access(
            client_for, _url(name, tournament), anon=404, viewer=403, scorer=403, host=302
        )
    assert_access(
        client_for,
        _url("setup_move", tournament),
        method="post",
        data={"action": "open"},
        anon=404,
        viewer=403,
        scorer=403,
    )


def test_the_old_addresses_redirect_into_the_wizard_steps(host_client, started):
    _two_leagues(started)
    expected = {
        "setup_leagues": _url("league_select", started),
        "setup_days": _url("calendar", started),
        "setup_venue": _url("field_list_all", started),
        "setup_plans": _url("stage_series", started),
        "setup_people": _url("staff_roles", started),
        "setup_review": _url("dashboard", started) + "#todo",
    }
    for name, target in expected.items():
        response = host_client.get(_url(name, started))
        assert response.status_code == 302 and response["Location"] == target, name


def test_the_schedule_blocks_step_is_a_stub_pending_a_decision(host_client, started):
    response = host_client.get(_url("setup_step", started, key="blocks"))
    assert response.status_code == 200
    assert b"not available yet" in response.content
    for key in ("leagues", "nope"):
        response = host_client.get(_url("setup_step", started, key=key))
        assert response.status_code == 302 and response["Location"] == _url("setup", started)


# -- the bar --------------------------------------------------------------------------------------


def test_the_bar_shows_on_the_step_page_with_progress_and_the_next_step(host_client, started):
    html = host_client.get(_url("league_select", started)).content.decode()
    assert "data-wizard-bar" in html
    assert "Step 2 of 12: Leagues" in html
    assert "Continue to League settings" in html
    assert html.count('<button type="submit" class="wizard-pill') == 12
    assert "wizard-pill done" in html  # Basics


def test_the_bar_says_so_when_the_host_is_on_another_page(host_client, started):
    html = host_client.get(_url("team_list_all", started)).content.decode()
    assert "this page is not part of the setup wizard" in html
    assert "Return to step 2" in html
    assert "Continue to" not in html


def test_there_is_no_bar_for_a_tournament_without_a_wizard_or_after_close(host_client, tournament):
    assert "data-wizard-bar" not in host_client.get(_url("edit", tournament)).content.decode()
    wizard.enable(tournament)
    assert "data-wizard-bar" in host_client.get(_url("edit", tournament)).content.decode()
    _move(host_client, tournament, "close", next=_url("edit", tournament))
    assert "data-wizard-bar" not in host_client.get(_url("edit", tournament)).content.decode()
    assert _fresh(tournament).setup_wizard["closed"] is True


def test_only_hosts_see_the_bar(client_for, started):
    html = client_for("scorer").get(_url("dashboard", started)).content.decode()
    assert "data-wizard-bar" not in html


# -- continue, back, skip -------------------------------------------------------------------------


def test_continue_marks_the_step_done_and_opens_the_next_page(host_client, started):
    response = _move(host_client, started, "continue", step="leagues")
    assert response.status_code == 302
    state = _fresh(started).setup_wizard
    assert state["steps"]["leagues"] == "done"
    assert state["current"] == "lset"
    # No leagues yet: the walk has no page of its own and shows the league list.
    assert response["Location"] == _url("league_list", started)


def test_skip_marks_the_step_skipped_and_moves_on(host_client, started):
    _move(host_client, started, "skip", step="leagues")
    state = _fresh(started).setup_wizard
    assert state["steps"]["leagues"] == "skipped"
    assert state["current"] == "lset"


def test_back_goes_to_the_step_before_and_changes_nothing_else(host_client, started):
    response = _move(host_client, started, "back", step="leagues")
    assert response["Location"] == _url("edit", started)
    state = _fresh(started).setup_wizard
    assert state["current"] == "basics"
    assert state["steps"] == {"basics": "done"}


def test_a_move_from_a_page_the_cursor_left_does_not_move_again(host_client, started):
    """ "Save and continue" saves the page first; when the save already went on, Continue only
    follows the cursor."""
    _two_leagues(started)
    wizard.go(started, wizard.Position("lset", "SV"))
    response = _move(host_client, started, "continue", step="lset", league="RL")
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
    assert _fresh(started).setup_wizard["current"] == "lset"
    assert "lset" not in _fresh(started).setup_wizard["steps"]


def test_the_last_step_finishes_setup_and_lands_on_the_dashboard_todos(host_client, started):
    wizard.go(started, wizard.Position(wizard.LAST))
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "Finish setup" in html
    response = _move(host_client, started, "finish")
    assert response["Location"] == _url("dashboard", started) + "#todo"
    state = _fresh(started).setup_wizard
    assert state["closed"] and state["steps"][wizard.LAST] == "done"


def test_there_is_no_review_step_and_a_stored_review_key_is_ignored(started):
    assert "review" not in wizard.KEYS
    assert wizard.LAST == "remind"
    wizard.mark(started, "review", wizard.DONE)
    assert wizard.open_count(started) == len(wizard.STEPS) - 1  # only Basics is done


def test_the_old_overview_redirects_to_the_dashboard_todos(host_client, started):
    response = host_client.get(_url("setup", started))
    assert response.status_code == 302
    assert response["Location"] == _url("dashboard", started) + "#todo"


def test_the_banner_button_goes_back_to_the_wizard(host_client, started):
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Go back to Setup Wizard" in html


def test_open_reopens_a_closed_bar_and_starts_a_tournament_that_had_no_wizard(
    host_client, tournament
):
    assert not wizard.enabled(tournament)
    response = _move(host_client, tournament, "open")
    assert response["Location"] == _url("edit", tournament)
    assert wizard.enabled(_fresh(tournament))
    _move(host_client, tournament, "close")
    assert not wizard.bar_open(_fresh(tournament))
    _move(host_client, tournament, "open")
    assert wizard.bar_open(_fresh(tournament))


def test_an_unknown_action_or_step_is_a_404(host_client, started):
    assert _move(host_client, started, "explode").status_code == 404
    assert _move(host_client, started, "go", key="nope").status_code == 404


# -- the league walk (S5) ---------------------------------------------------------------------


def test_continue_walks_the_settings_page_of_each_league_in_turn(host_client, started):
    _two_leagues(started)
    response = _move(host_client, started, "continue", step="leagues")
    assert response["Location"] == _url("league_edit", started, abbrev="RL")
    html = host_client.get(response["Location"]).content.decode()
    assert "Step 3 of 12: League settings (RL)" in html
    assert "Continue to League settings (SV)" in html
    response = _move(host_client, started, "continue", step="lset", league="RL")
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
    assert "lset" not in _fresh(started).setup_wizard["steps"]
    response = _move(host_client, started, "continue", step="lset", league="SV")
    assert response["Location"] == _url("field_list_all", started)
    assert _fresh(started).setup_wizard["steps"]["lset"] == "done"


def test_saving_a_league_in_the_walk_goes_on_to_the_next_league(host_client, started):
    rl, _sv = _two_leagues(started)
    wizard.go(started, wizard.Position("lset", "RL"))
    form = host_client.get(_url("league_edit", started, abbrev="RL")).context["form"]
    data = {name: form.initial.get(name) or "" for name in form.fields}
    data["name"] = "Rescue Line One"
    data["points_win"], data["points_draw"], data["points_loss"] = 3, 1, 0
    response = host_client.post(_url("league_edit", started, abbrev="RL"), data)
    assert response.status_code == 302, getattr(response, "context", None)
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
    rl.refresh_from_db()
    assert rl.name == "Rescue Line One"
    assert _fresh(started).setup_wizard["league"] == "SV"


def test_new_league_inside_the_wizard_carries_on_to_the_next_step(host_client, started):
    """W-14: saving + New league on the Leagues step goes on like Continue does."""
    data = {
        "name": "Infrared",
        "abbrev": "IR",
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }
    response = host_client.post(_url("league_create", started), data)
    assert response.status_code == 302, getattr(response, "context", None)
    assert response["Location"] == _url("league_edit", started, abbrev="IR")
    state = _fresh(started).setup_wizard
    assert state["current"] == "lset" and state["steps"]["leagues"] == "done"


def test_new_league_outside_the_wizard_step_goes_to_the_league_page(host_client, started):
    wizard.go(started, wizard.Position("tables"))
    data = {
        "name": "Infrared",
        "abbrev": "IR",
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }
    response = host_client.post(_url("league_create", started), data)
    assert response["Location"] == _url("league_detail", started, abbrev="IR")
    assert _fresh(started).setup_wizard["current"] == "tables"


def test_saving_a_league_outside_the_walk_behaves_as_before(host_client, started):
    _two_leagues(started)
    wizard.go(started, wizard.Position("tables"))
    form = host_client.get(_url("league_edit", started, abbrev="RL")).context["form"]
    data = {name: form.initial.get(name) or "" for name in form.fields}
    data["points_win"], data["points_draw"], data["points_loss"] = 3, 1, 0
    response = host_client.post(_url("league_edit", started, abbrev="RL"), data)
    assert response["Location"] == _url("league_detail", started, abbrev="RL")


def test_the_leagues_step_preticks_the_four_soccer_leagues_and_saving_goes_to_the_first(
    host_client, started
):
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
    response = host_client.post(
        _url("league_select", started),
        {"leagues": ["RM", "SIR", "SV"]},
    )
    assert list(started.leagues.order_by("order").values_list("abbrev", flat=True)) == [
        "RM",
        "SIR",
        "SV",
    ]
    assert response["Location"] == _url("league_edit", started, abbrev="RM")
    assert _fresh(started).setup_wizard["steps"]["leagues"] == "done"


def test_without_a_template_or_outside_the_wizard_nothing_is_preticked(host_client, tournament):
    rows = host_client.get(_url("league_select", tournament)).context["rows"]
    assert not any(row.checked for row in rows)
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("leagues"))
    rows = host_client.get(_url("league_select", tournament)).context["rows"]
    assert not any(row.checked for row in rows)


# -- warnings, never blocks (S15, S25) ---------------------------------------------------------------


def test_a_step_that_needs_a_skipped_one_warns_with_a_link_and_stays_usable(host_client, started):
    _move(host_client, started, "skip", step="leagues")
    response = host_client.get(_url("league_list", started))
    html = response.content.decode()
    assert response.status_code == 200
    assert "wizard-warning" in html
    assert "was skipped" in html
    assert f'href="{_url("league_select", started)}"' in html


def test_a_step_with_no_ticked_league_warns_in_the_same_way(host_client, started):
    html = host_client.get(_url("league_list", started)).content.decode()
    assert "no league is ticked" in html
    _two_leagues(started)
    assert "wizard-warning" not in host_client.get(_url("league_list", started)).content.decode()


def test_blockers_follow_the_agreed_dependencies(started):
    assert [s.key for s, _ in wizard.blockers(started, "stages", league_count=0)] == ["leagues"]
    assert wizard.blockers(started, "teams", league_count=0) == []
    wizard.mark(started, "stages", wizard.SKIPPED)
    wizard.mark(started, "tables", wizard.SKIPPED)
    assert {s.key for s, _ in wizard.blockers(started, "blocks", league_count=2)} == {
        "stages",
        "tables",
    }


def test_skipping_never_blocks_the_next_step(host_client, started):
    for _ in range(10):
        response = _move(host_client, started, "skip", step=_fresh(started).setup_wizard["current"])
        assert response.status_code == 302
    assert wizard.position(_fresh(started)).step == wizard.LAST
    assert len(wizard.pending(_fresh(started))) == 1  # the last step itself


# -- the date range (S3) and the labels (S4) ------------------------------------------------------


def test_the_create_and_edit_forms_carry_the_date_range_hooks(
    host_client, region_admin_client, tournament
):
    for client, url in (
        (region_admin_client, reverse("core:tournament_create")),
        (host_client, _url("edit", tournament)),
    ):
        html = client.get(url).content.decode()
        assert 'data-date-range="start"' in html and 'data-date-range="end"' in html
        assert "js/date_range.js" in html
        assert 'type="date"' in html  # the plain inputs stay: the no-JS fallback


def test_the_day_times_are_labelled_earliest_start_and_latest_end(host_client, tournament):
    html = host_client.get(_url("edit", tournament)).content.decode()
    assert "Earliest match start" in html and "Latest match end" in html
    assert "Day starts at" not in html and "Day ends at" not in html


def test_a_tournament_of_any_length_is_accepted(host_client, tournament):
    form = host_client.get(_url("edit", tournament)).context["form"]
    data = {name: form.initial.get(name) or "" for name in form.fields}
    data["start_date"] = "2027-11-13"
    data["end_date"] = "2027-11-19"
    data["timezone"] = tournament.timezone
    response = host_client.post(_url("edit", tournament), data)
    assert response.status_code == 302, (
        getattr(response, "context", {}) and response.context["form"].errors
    )
    tournament.refresh_from_db()
    assert (tournament.end_date - tournament.start_date).days == 6


def test_saving_the_basics_in_the_wizard_stays_on_the_step(host_client, started):
    wizard.go(started, wizard.Position("basics"))
    form = host_client.get(_url("edit", started)).context["form"]
    data = {name: form.initial.get(name) or "" for name in form.fields}
    data["timezone"] = started.timezone
    response = host_client.post(_url("edit", started), data)
    assert response.status_code == 302
    assert response["Location"] == _url("edit", started)


def test_creating_a_tournament_starts_the_wizard_on_the_leagues_step(
    tournament, region_admin_client
):
    response = region_admin_client.post(
        reverse("core:tournament_create"),
        {
            "name": "Wizard Open",
            "slug": "wizard-open",
            "region": tournament.region,
            "start_date": "2027-11-13",
            "end_date": "2027-11-15",
            "timezone": "Europe/Berlin",
            "start_from": "rcj-standard",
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


# -- the banner, the badge and the to-dos (S20, S27) ----------------------------------------------


def test_the_dashboard_shows_the_banner_until_every_step_is_done(host_client, started):
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Setup wizard incomplete" in html
    assert "11 setup steps still open" in html  # every step is a to-do
    assert "Get set up" not in html  # the older checklist gives way to the wizard
    for key in wizard.KEYS:
        wizard.mark(started, key, wizard.SKIPPED if key != "basics" else wizard.DONE)
    # A skipped step stays open in the to-do list, so it stays in the banner (V5-12).
    assert "Setup wizard incomplete" in host_client.get(_url("dashboard", started)).content.decode()
    for key in wizard.KEYS:
        wizard.mark(started, key, wizard.DONE)
    assert (
        "Setup wizard incomplete"
        not in host_client.get(_url("dashboard", started)).content.decode()
    )


def test_closing_the_bar_leaves_the_banner(host_client, started):
    _move(host_client, started, "close")
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "data-wizard-bar" not in html
    assert "Setup wizard incomplete" in html


def test_a_tournament_without_a_wizard_has_no_banner_and_keeps_its_checklist(
    host_client, tournament
):
    html = host_client.get(_url("dashboard", tournament)).content.decode()
    assert "Setup wizard incomplete" not in html
    assert "Get set up" in html


def test_the_sidebar_badge_counts_the_open_steps_on_every_page(host_client, started):
    html = host_client.get(_url("team_list_all", started)).content.decode()
    assert 'class="side-badge"' in html
    assert ">11</span>" in html
    wizard.mark(started, "teams", wizard.SKIPPED)  # skipped stays open
    assert ">11</span>" in host_client.get(_url("team_list_all", started)).content.decode()
    wizard.mark(started, "teams", wizard.DONE)
    assert ">10</span>" in host_client.get(_url("team_list_all", started)).content.decode()


def test_no_badge_for_a_tournament_without_a_wizard(host_client, tournament):
    html = host_client.get(_url("team_list_all", tournament)).content.decode()
    assert "side-badge" not in html and "Setup wizard" in html


def test_a_non_host_sees_neither_badge_nor_item(client_for, started):
    html = client_for("scorer").get(_url("team_list_all", started)).content.decode()
    assert "Setup wizard" not in html and "side-badge" not in html


def test_the_steps_are_dashboard_to_dos_and_a_skipped_one_stays_open(host_client, started):
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Setup wizard, step 2: Leagues" in html
    wizard.mark(started, "leagues", wizard.DONE)
    wizard.mark(started, "teams", wizard.SKIPPED)
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Setup wizard, step 5: Teams" in html
    assert "You skipped this step." in html


def test_a_deleted_league_does_not_strand_the_cursor(host_client, started):
    rl, _sv = _two_leagues(started)
    wizard.go(started, wizard.Position("lset", "RL"))
    League.objects.filter(pk=rl.pk).delete()
    response = host_client.get(_url("league_list", started))
    assert response.status_code == 200
    response = _move(host_client, started, "go", key="lset")
    assert response["Location"] == _url("league_edit", started, abbrev="SV")
