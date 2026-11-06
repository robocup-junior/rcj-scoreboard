"""Setup wizard part 2a: Fields and tables, Teams, Participants, Stages, and the follow-ups
(Skip asks when there are unsaved changes; the to-dos are coherent)."""

import re
from pathlib import Path

import pytest
from django.urls import reverse

from core import field_setup, setup_templates, wizard
from core.models import Field
from core.setup_apply import apply_template
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


def _at(tournament, step):
    wizard.go(tournament, wizard.Position(step))


# -- Fields and tables ------------------------------------------------------------------------


def test_the_fields_page_shows_the_names_editor_with_the_existing_fields(host_client, started):
    FieldFactory(tournament=started, name="Table 1", short_name="T1")
    FieldFactory(tournament=started, name="Table 2", short_name="T2")
    _at(started, "tables")
    html = host_client.get(_url("field_list_all", started)).content.decode()
    assert "data-field-names" in html and 'value="Table 1"' in html and 'value="Table 2"' in html
    assert 'value="Table"' in html  # an existing prefix is prefilled for the next batch
    assert "data-wizard-bar" in html


def test_the_editor_is_the_same_component_inside_and_outside_the_wizard(host_client, started):
    FieldFactory(tournament=started, name="Table 1", short_name="T1")
    wizard.close(started)
    plain = host_client.get(_url("field_list_all", started)).content.decode()
    _at(started, "tables")
    inside = host_client.get(_url("field_list_all", started)).content.decode()
    assert "data-wizard-bar" not in plain and "data-wizard-bar" in inside

    def editor(html):
        html = re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", html)
        return html[
            html.index("data-field-names") : html.index(
                "</section>", html.index("data-field-names")
            )
        ]

    assert editor(plain) == editor(inside)


def test_bulk_add_only_drafts_rows_and_creates_nothing(host_client, started):
    FieldFactory(tournament=started, name="Table 4", short_name="T4")
    response = host_client.post(
        _url("field_names_all", started),
        {
            f"existing_{Field.objects.get().pk}": "Table 4",
            "add": "bulk",
            "bulk_prefix": "Table",
            "bulk_count": "3",
        },
    )
    html = response.content.decode()
    assert response.status_code == 200
    for name in ("Table 5", "Table 6", "Table 7"):
        assert f'value="{name}"' in html
    assert Field.objects.count() == 1  # R35: nothing is created until Save


def test_save_creates_the_drafts_and_renames(host_client, started):
    old = FieldFactory(tournament=started, name="Table 1", short_name="T1")
    response = host_client.post(
        _url("field_names_all", started),
        {f"existing_{old.pk}": "Court 1", "new": ["Table 2", "", "Table 3"]},
    )
    assert response.status_code == 302
    assert sorted(Field.objects.values_list("name", flat=True)) == ["Court 1", "Table 2", "Table 3"]
    assert Field.objects.get(name="Table 3").short_name == "T3"
    assert not Field.objects.get(name="Table 3").leagues.exists()  # any league


def test_save_names_the_created_fields_and_lands_on_the_fields_heading(host_client, started):
    response = host_client.post(_url("field_names_all", started), {"new": ["Table 2", "Table 3"]})
    assert response["Location"].endswith("#fields-list")
    page = host_client.get(response["Location"].split("#")[0]).content.decode()
    assert "created 2 fields (Table 2, Table 3)" in page
    assert 'id="fields-list"' in page


def test_a_new_field_takes_its_table_type_and_league_from_the_league_it_is_made_for(
    host_client, started
):
    league = LeagueFactory(tournament=started, abbrev="SIR", table_type="2v2")
    host_client.post(
        _url("field_names_all", started), {"new": ["Table 2"], "new_league": [str(league.pk)]}
    )
    field = Field.objects.get(name="Table 2")
    assert field.table_type == "2v2"
    assert list(field.leagues.all()) == [league]
    host_client.post(_url("field_names_all", started), {"new": ["Table 3"], "new_league": [""]})
    assert Field.objects.get(name="Table 3").table_type == "other"


def test_the_fields_list_comes_before_the_editor(host_client, started):
    FieldFactory(tournament=started, name="Table 1", short_name="T1")
    html = host_client.get(_url("field_list_all", started)).content.decode()
    assert html.index('id="fields-list"') < html.index("<table") < html.index("data-field-names")


def test_save_twice_does_not_duplicate_and_refuses_repeats(host_client, started):
    FieldFactory(tournament=started, name="Table 1", short_name="T1")
    response = host_client.post(_url("field_names_all", started), {"new": ["Table 1"]})
    assert response.status_code == 200 and "used twice" in response.content.decode()
    assert Field.objects.count() == 1
    host_client.post(_url("field_names_all", started), {"new": ["Table 2"]})
    host_client.post(_url("field_names_all", started), {"new": []})
    assert Field.objects.count() == 2


def test_a_bad_name_saves_nothing(host_client, started):
    response = host_client.post(_url("field_names_all", started), {"new": ["Table 2", "Pitch"]})
    assert response.status_code == 200 and "must contain a number" in response.content.decode()
    assert not Field.objects.exists()


def test_each_draft_keeps_the_league_it_was_added_for(host_client, started):
    """W-12: two bulk adds for different leagues, then one Save: nobody moves to the last pick."""
    first = LeagueFactory(tournament=started, abbrev="AA")
    second = LeagueFactory(tournament=started, abbrev="BB")
    url = _url("field_names_all", started)
    page = host_client.post(
        url, {"add": "bulk", "bulk_prefix": "A", "bulk_count": "2", "league": first.pk}
    )
    assert "new for AA" in page.content.decode()
    page = host_client.post(
        url,
        {
            "add": "bulk",
            "bulk_prefix": "B",
            "bulk_count": "1",
            "league": second.pk,
            "new": ["A 1", "A 2"],
            "new_league": [first.pk, first.pk],
        },
    )
    html = page.content.decode()
    assert html.count("new for AA") == 2 and html.count("new for BB") == 1
    host_client.post(
        url,
        {
            "new": ["A 1", "A 2", "B 1"],
            "new_league": [first.pk, first.pk, second.pk],
            "league": second.pk,
        },
    )
    assert [list(f.leagues.all()) for f in Field.objects.order_by("name")] == [
        [first],
        [first],
        [second],
    ]


def test_new_fields_can_belong_to_a_league(host_client, started):
    league = LeagueFactory(tournament=started, abbrev="SV")
    host_client.post(_url("field_names_all", started), {"new": ["Table 1"], "league": league.pk})
    assert list(Field.objects.get().leagues.all()) == [league]


def test_the_service_numbers_on_from_the_highest_in_use(started):
    FieldFactory(tournament=started, name="Table 9", short_name="T9")
    assert field_setup.numbered_names(started, "Table", 2) == ["Table 10", "Table 11"]
    assert field_setup.numbered_names(started, "Table", 2, pending=["Table 12"]) == [
        "Table 13",
        "Table 14",
    ]
    assert field_setup.existing_prefix(started) == "Table"
    assert field_setup.derive_short_name("Court 12") == "C12"


def test_add_one_gives_an_empty_draft_row(host_client, started):
    html = host_client.post(_url("field_names_all", started), {"add": "one"}).content.decode()
    assert "data-draft" in html


def test_names_editor_access(client_for, tournament):
    url = _url("field_names_all", tournament)
    assert_access(client_for, url, method="post", anon=404, viewer=403, scorer=403, host=302)
    assert client_for("host").get(url).status_code == 302


# -- Teams --------------------------------------------------------------------------------------


def test_teams_step_says_registration_comes_and_can_be_completed_with_none(host_client, started):
    _at(started, "teams")
    html = host_client.get(_url("team_list_all", started)).content.decode()
    assert "data-wizard-teams-note" in html and "#524" not in html and "is planned" in html
    # Continue with no teams marks the step done.
    host_client.post(
        _url("setup_move", started), {"action": "continue", "step": "teams", "league": ""}
    )
    started.refresh_from_db()
    assert wizard.status(started, "teams") == wizard.DONE


def test_the_teams_note_is_not_shown_outside_the_wizard(host_client, started):
    wizard.close(started)
    assert b"data-wizard-teams-note" not in host_client.get(_url("team_list_all", started)).content


# -- Participants -------------------------------------------------------------------------------


def test_participants_page_has_the_join_panel(host_client, started):
    _at(started, "people")
    html = host_client.get(_url("staff_roles", started)).content.decode()
    assert "data-join-panel" in html and "Join links" in html and "Approvals" in html
    assert "data-wizard-bar" in html and "Invite by e-mail" in html
    assert "Show volunteer application on tournament page" in html
    assert "Accept volunteer requests" not in html
    assert "Other volunteers may accept or decline volunteer requests" in html
    assert "Rescue: Document reviewer" in html and "Soccer: Scorekeeper" in html


def test_join_link_buttons_come_back_to_the_page(host_client, started):
    here = _url("staff_roles", started)
    response = host_client.post(
        _url("join_link_create", started), {"action": "create", "label": "Referees", "next": here}
    )
    assert response.status_code == 302 and response["Location"] == here
    assert started.join_links.filter(label="Referees").exists()


def test_join_settings_save_the_four_approval_boxes(host_client, started):
    response = host_client.post(
        _url("join_settings", started),
        {"panel": "join", "accept_volunteer_requests": "on", "next": _url("staff_roles", started)},
    )
    assert response.status_code == 302
    started.refresh_from_db()
    assert started.accept_volunteer_requests is True
    assert started.volunteers_may_decide_requests is False
    assert started.show_join_link_to_members is False
    assert started.referees_may_decide_requests is False
    host_client.post(
        _url("join_settings", started),
        {
            "panel": "join",
            "referees_may_decide_requests": "on",
            "next": _url("staff_roles", started),
        },
    )
    started.refresh_from_db()
    assert started.referees_may_decide_requests is True


def test_the_panel_and_the_settings_page_use_the_same_labels(host_client, started):
    panel = host_client.get(_url("staff_roles", started)).content.decode()
    settings_page = host_client.get(_url("edit", started)).content.decode()
    for label in (
        "Show the referee join link to members",
        "Show volunteer application on tournament page",
        "Other volunteers may accept or decline volunteer requests",
        "Referees may accept or decline volunteer requests",
    ):
        assert label in panel and label in settings_page


def test_join_settings_access(client_for, tournament):
    assert_access(
        client_for,
        _url("join_settings", tournament),
        method="post",
        anon=404,
        viewer=403,
        scorer=403,
        host=302,
    )


# -- Stages -------------------------------------------------------------------------------------


def _row(abbrev, i, **fields):
    return {f"s.{abbrev}.{i}.{k}": v for k, v in fields.items()}


def test_stages_page_lists_each_soccer_league_with_a_first_stage_row(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    LeagueFactory(tournament=started, abbrev="RL", league_type="rescue")
    _at(started, "stages")
    html = host_client.get(_url("stage_series", started)).content.decode()
    assert "data-stage-row" in html and "First stage" in html and "Add stage" in html
    assert "SV" in html and "data-wizard-bar" in html


def test_add_stage_makes_a_draft_row_without_saving(host_client, started):
    league = LeagueFactory(tournament=started, abbrev="SV")
    data = {"add_stage": "SV", **_row("SV", 0, name="Swiss", kind="swiss")}
    html = host_client.post(_url("stage_series", started), data).content.decode()
    assert "Stage 2" in html and not league.stages.exists()


def test_add_stage_keeps_a_row_typed_before_its_name(host_client, started):
    """W-13: Swiss rounds typed first, then Add stage: the row and its value stay."""
    LeagueFactory(tournament=started, abbrev="SV")
    data = {"add_stage": "SV", **_row("SV", 0, name="", kind="swiss", rounds="5")}
    html = host_client.post(_url("stage_series", started), data).content.decode()
    assert 'name="s.SV.0.rounds" type="number" min="1" value="5"' in html
    assert "Stage 2" in html


def test_a_knockouts_team_count_is_still_shown_after_save(host_client, started):
    """W-13: "best N" = 4 on the Finals stage is not blank again after Save."""
    league = LeagueFactory(tournament=started, abbrev="SV")
    data = {
        **_row("SV", 0, name="Swiss", kind="swiss", rounds="4"),
        **_row("SV", 1, name="Finals", kind="knockout", size="4", intake="best_n", n="4"),
    }
    assert host_client.post(_url("stage_series", started), data).status_code == 302
    assert league.stages.count() == 2
    html = host_client.get(_url("stage_series", started)).content.decode()
    assert 'name="s.SV.1.n" type="number" min="1" value="4"' in html


def test_saving_the_series_creates_the_stages_and_the_fixtures(host_client, started):
    league = LeagueFactory(tournament=started, abbrev="SV")
    for i in range(1, 5):
        TeamFactory(league=league, seed=i)
    data = {
        **_row("SV", 0, name="Groups", kind="group", groups="2", legs="1"),
        **_row("SV", 1, name="Finals", kind="knockout", size="4", intake="group_top", n="2"),
    }
    response = host_client.post(_url("stage_series", started), data)
    assert response.status_code == 302
    first, finals = league.stages.order_by("order")
    assert first.matches.count() == 2  # 2 teams per group: one match each
    assert finals.soccer_config.takes_to_place == 4
    # Saving the same page again edits, never repeats.
    again = {
        **_row("SV", 0, id=first.pk, name="Group phase", kind="group", groups="2", legs="1"),
        **_row(
            "SV",
            1,
            id=finals.pk,
            name="Finals",
            kind="knockout",
            size="4",
            intake="group_top",
            n="2",
        ),
    }
    host_client.post(_url("stage_series", started), again)
    assert league.stages.count() == 2 and league.stages.get(order=1).name == "Group phase"


def test_a_series_that_does_not_fit_shows_the_problem_and_saves_nothing(host_client, started):
    league = LeagueFactory(tournament=started, abbrev="SV")
    data = {
        **_row("SV", 0, name="Swiss", kind="swiss"),
        **_row("SV", 1, name="Finals", kind="knockout", size="4", intake="group_top", n="2"),
    }
    response = host_client.post(_url("stage_series", started), data)
    assert response.status_code == 200 and "group phase just before" in response.content.decode()
    assert not league.stages.exists()


def test_stage_series_access(client_for, tournament):
    assert_access(
        client_for, _url("stage_series", tournament), anon=404, viewer=403, scorer=403, host=200
    )


def test_the_stages_step_goes_to_the_series_page(started):
    assert wizard.page_url(started, wizard.Position("stages")) == _url("stage_series", started)


# -- the follow-ups -----------------------------------------------------------------------------


def test_skip_asks_before_leaving_a_page_with_unsaved_changes(host_client, started):
    _at(started, "tables")
    html = host_client.get(_url("field_list_all", started)).content.decode()
    at = html.index('value="skip"')
    skip = html[html.rindex("<form", 0, at) : at]
    assert "data-wizard-guard" in skip and "data-wizard-skip" in skip
    script = Path("static/js/wizard.js").read_text()
    assert "data-wizard-skip" in script and "Save and continue" in html


def test_league_todos_covered_by_a_wizard_step_show_once(started):
    from core.todo import TodoContext, tournament_todo

    league = LeagueFactory(tournament=started, abbrev="SV")
    staff = None

    def keys():
        ctx = TodoContext.load(started, staff=staff)
        grouped = tournament_todo(started, staff=staff, ctx=ctx)
        return {item.key for items in grouped.values() for item in items}

    shown = keys()
    assert "wizard:teams" in shown and "wizard:tables" in shown and "wizard:stages" in shown
    for part in ("fields", "teams", "plan"):
        assert f"league:{league.pk}:{part}" not in shown
    # Done steps hand the job back to the league's own item when it is still open.
    wizard.mark(started, "teams", wizard.DONE)
    started.refresh_from_db()
    assert f"league:{league.pk}:teams" in keys()
    assert f"league:{league.pk}:inspection" in keys()  # not covered by a step in 2a


def test_the_old_get_set_up_checklist_is_hidden_for_wizard_tournaments(host_client, started):
    html = host_client.get(_url("dashboard", started)).content.decode()
    assert "Get set up" not in html


def test_every_page_loads_the_data_confirm_handler(host_client, started):
    # V5-8: data-confirm forms work on pages that do not load join_link.js, so the handler
    # must come from the base page (the join links panel moved to the Referees page, step 7).
    _at(started, "people")
    html = host_client.get(_url("staff_roles", started)).content.decode()
    assert "js/confirm_forms.js" in html


def test_banner_badge_and_todo_list_share_one_count(host_client, started):
    # V5-12: a skipped step stays open in the to-do list, so it stays in the count too.
    from core.todo import TodoContext, tournament_todo

    wizard.mark(started, "teams", wizard.SKIPPED)
    started.refresh_from_db()
    ctx = TodoContext.load(started, staff=None)
    listed = [
        item
        for items in tournament_todo(started, staff=None, ctx=ctx).values()
        for item in items
        if item.key.startswith("wizard:") and item.state == "open"
    ]
    assert wizard.open_count(started) == len(listed)
    page = host_client.get(_url("dashboard", started))
    assert page.context["wizard_open"] == len(listed)


def test_a_setup_step_to_do_cannot_be_dismissed(host_client, started):
    response = host_client.post(_url("todo_dismiss", started), {"key": "wizard:teams"})
    assert response.status_code == 403
    assert not started.todo_dismissals.exists()


def test_only_a_host_moves_the_wizard_cursor(started, rf):
    # V5-14: a committee member saving a page the cursor is on must not advance it.
    from tests.helpers import make_caller

    _at(started, "leagues")
    for role, moves in (("host", True), ("soccer.committee", False), ("scorer", False)):
        request = rf.get("/")
        request.user = make_caller(role, started)
        assert wizard.on_step(request, started, "leagues") is moves, role


def test_a_change_builds_on_the_stored_state_not_a_stale_copy(started):
    # V5-15: two tabs: the second tab's tournament object is older than the row.
    from core.models import Tournament

    stale = Tournament.objects.get(pk=started.pk)
    wizard.mark(started, "teams", wizard.DONE)  # another tab saved
    wizard.save_series_meta(stale, {"7": {"groups": 3}})
    fresh = Tournament.objects.get(pk=started.pk)
    assert wizard.status(fresh, "teams") == wizard.DONE
    assert wizard.series_meta(fresh) == {"7": {"groups": 3}}


def test_close_is_guarded_and_every_move_names_its_save_button(host_client, started):
    # V5-21 (and the save-every-form script of V5-20).
    _at(started, "tables")
    html = host_client.get(_url("field_list_all", started)).content.decode()
    bar = html[html.index("data-wizard-bar") : html.index("<dialog")]
    for action, label in (
        ("back", "Save and go back"),
        ("continue", "Save and continue"),
        ("close", "Save and close"),
    ):
        at = bar.index(f'value="{action}"')
        form = bar[bar.rindex("<form", 0, at) : at]
        assert "data-wizard-guard" in form and f'data-wizard-label="{label}"' in form, action
    script = Path("static/js/wizard.js").read_text()
    assert "data-wizard-label" in script and "saveAllThen" in script
    assert "(needs an earlier step first)" in html or 'class="wizard-pill' in html


def test_league_todos_stay_for_staff_who_are_not_the_host(started):
    # V5-26: the covering wizard to-do is the host's, so a committee member keeps the league's.
    from core.scopes import staff_snapshot
    from core.todo import TodoContext, tournament_todo
    from tests.helpers import make_caller

    league = LeagueFactory(tournament=started, abbrev="SV")
    committee = staff_snapshot(make_caller("soccer.committee", started), started)
    host = staff_snapshot(make_caller("host", started), started)

    def keys(staff):
        ctx = TodoContext.load(started, staff=staff)
        grouped = tournament_todo(started, staff=staff, ctx=ctx)
        return {item.key for items in grouped.values() for item in items}

    assert f"league:{league.pk}:teams" in keys(committee)
    assert f"league:{league.pk}:teams" not in keys(host)
