"""Setup wizard part 2a: Fields and tables, Teams, Participants, Stages, and the follow-ups
(Skip asks when there are unsaved changes; the to-dos are coherent)."""

import pytest
from django.urls import reverse

from core.fields import setup as field_setup
from core.setup import setup_templates, wizard
from core.setup.apply_template import apply_template
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from tests.helpers import join_settings_token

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


# -- Fields, Teams and Participants -----------------------------------------------------------


def test_the_fields_teams_and_participants_steps(host_client, started):
    """Slow: three steps with about 15 requests between them."""

    FieldFactory(tournament=started, name="Table 1", short_name="T1")
    FieldFactory(tournament=started, name="Table 2", short_name="T2")
    _at(started, "tables")
    page = host_client.get(_url("locations", started))
    names = {loc["name"] for loc in page.context["panel_data"]["locations"]}
    assert {"Table 1", "Table 2"} <= names
    assert "data-wizard-bar" in page.content.decode()
    # The service numbers on from the highest in use.
    FieldFactory(tournament=started, name="Table 9", short_name="T9")
    assert field_setup.numbered_names(started, "Table", 2) == ["Table 10", "Table 11"]
    assert field_setup.derive_short_name("Court 12") == "C12"

    # Teams: the step says registration comes, and Continue with no teams marks it done.
    _at(started, "teams")
    html = host_client.get(_url("team_list_all", started)).content.decode()
    assert "data-wizard-teams-note" in html and "#524" not in html and "is planned" in html
    host_client.post(
        _url("setup_move", started), {"action": "continue", "step": "teams", "league": ""}
    )
    started.refresh_from_db()
    assert wizard.status(started, "teams") == wizard.DONE

    # Participants: the join panel, with its settings on this page and not in the tournament's.
    _at(started, "people")
    html = host_client.get(_url("join_links", started)).content.decode()
    assert "data-join-panel" in html and "Join links" in html and "Approvals" in html
    assert "data-wizard-bar" in html and _url("person_create", started) in html
    assert "Accept volunteer requests" not in html
    # Who decides is on Volunteer applications, Settings; what each role may do is on Roles, who
    # holds which on Everyone: the panel links to all three.
    assert _url("applications_settings", started) in html
    assert _url("roles", started) in html and _url("people", started) in html
    deciders = host_client.get(_url("applications_settings", started)).content.decode()
    settings_page = host_client.get(_url("edit", started)).content.decode()
    for label in (
        "Show the join links to members",
        "Show volunteer application on tournament page",
    ):
        assert label in html and label not in settings_page
    label = "Other volunteers may accept or decline volunteer requests"
    assert label in deciders and label not in settings_page
    assert "Referees may accept or decline volunteer requests" not in deciders
    # The buttons come back to the page.
    here = _url("join_links", started)
    response = host_client.post(
        _url("join_link_create", started), {"action": "create", "label": "Referees", "next": here}
    )
    assert response.status_code == 302 and response["Location"] == here
    assert started.join_links.filter(label="Referees").exists()
    # The three approval boxes are saved.
    response = host_client.post(
        _url("join_link_settings", started),
        {
            "panel": "join",
            "token": join_settings_token(started),
            "accept_volunteer_requests": "on",
            "next": here,
        },
    )
    assert response.status_code == 302
    started.refresh_from_db()
    assert started.accept_volunteer_requests is True
    assert started.volunteers_may_decide_requests is False
    assert started.show_join_link_to_members is False
    host_client.post(
        _url("join_link_settings", started),
        {
            "panel": "join",
            "token": join_settings_token(started),
            "volunteers_may_decide_requests": "on",
            "next": here,
        },
    )
    started.refresh_from_db()
    assert started.volunteers_may_decide_requests is True

    # The teams note is not shown outside the wizard.
    wizard.close(started)
    assert b"data-wizard-teams-note" not in host_client.get(_url("team_list_all", started)).content


# -- Stages -------------------------------------------------------------------------------------


def _row(abbrev, i, **fields):
    return {f"s.{abbrev}.{i}.{k}": v for k, v in fields.items()}


def test_the_stages_page_lists_soccer_leagues_and_add_stage_makes_draft_rows(host_client, started):
    """Slow: the series page and two Add stage posts."""

    league = LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    LeagueFactory(tournament=started, abbrev="RL", league_type="rescue")
    assert wizard.page_url(started, wizard.Position("stages")) == _url("stage_series", started)
    _at(started, "stages")
    html = host_client.get(_url("stage_series", started)).content.decode()
    assert "data-stage-row" in html and "First stage" in html and "Add stage" in html
    assert "SV" in html and "data-wizard-bar" in html
    data = {"add_stage": "SV", **_row("SV", 0, name="Swiss", kind="swiss")}
    html = host_client.post(_url("stage_series", started), data).content.decode()
    assert "Stage 2" in html and not league.stages.exists()
    # W-13: Swiss rounds typed first, then Add stage: the row and its value stay.
    data = {"add_stage": "SV", **_row("SV", 0, name="", kind="swiss", rounds="5")}
    html = host_client.post(_url("stage_series", started), data).content.decode()
    assert 'name="s.SV.0.rounds" type="number" min="1" value="5"' in html
    assert "Stage 2" in html


def test_a_series_is_checked_saved_and_edited_not_repeated(host_client, started):
    """Slow: saves series that generate fixtures for four teams."""

    league = LeagueFactory(tournament=started, abbrev="SV")
    # A series that does not fit shows the problem and saves nothing.
    data = {
        **_row("SV", 0, name="Swiss", kind="swiss"),
        **_row("SV", 1, name="Places", kind="round_robin", intake="group_top", n="2"),
    }
    response = host_client.post(_url("stage_series", started), data)
    assert response.status_code == 200 and "group phase just before" in response.content.decode()
    assert not league.stages.exists()
    # S04: a knockout takes its size tier by tier; another receiving stage keeps "best N / top
    # K" and its count after Save (W-13).
    data = {
        **_row("SV", 0, name="Swiss", kind="swiss", rounds="4"),
        **_row("SV", 1, name="Places", kind="round_robin", intake="best_n", n="6"),
        **_row("SV", 2, name="Finals", kind="knockout", size="4", intake="best_n", n="4"),
    }
    assert host_client.post(_url("stage_series", started), data).status_code == 302
    assert league.stages.count() == 3
    html = host_client.get(_url("stage_series", started)).content.decode()
    _first, places, finals = html.split("data-stage-row")[1:4]  # the page's script names it too
    assert "data-intake>" in places and 'data-for="knockout" hidden>' in places
    assert 'name="s.SV.1.n" type="number" min="1" value="6"' in places
    assert "data-intake hidden>" in finals and 'data-for="knockout">' in finals
    assert 'name="s.SV.2.n" type="number" min="1" value=""' in finals

    # Saving creates the stages and the fixtures; saving the same page again edits, never repeats.
    other = LeagueFactory(tournament=started, abbrev="S2")
    for i in range(1, 5):
        TeamFactory(league=other, seed=i)
    data = {
        **_row("S2", 0, name="Groups", kind="group", groups="2", legs="1"),
        **_row("S2", 1, name="Finals", kind="knockout", size="4", intake="group_top", n="2"),
    }
    response = host_client.post(_url("stage_series", started), data)
    assert response.status_code == 302
    first, finals = other.stages.order_by("order")
    assert first.matches.count() == 2  # 2 teams per group: one match each
    assert finals.soccer_config.takes_to_place == 4
    again = {
        **_row("S2", 0, id=first.pk, name="Group stage", kind="group", groups="2", legs="1"),
        **_row(
            "S2",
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
    assert other.stages.count() == 2 and other.stages.get(order=1).name == "Group stage"


# -- the follow-ups -----------------------------------------------------------------------------


def test_the_follow_ups_keep_the_to_dos_and_the_cursor_coherent(host_client, started, rf):
    """Slow: nine to-do lists and a dashboard load."""

    from core.models import Tournament
    from core.scopes import staff_snapshot
    from core.setup.todo import TodoContext, tournament_todo
    from tests.helpers import make_caller

    league = LeagueFactory(tournament=started, abbrev="SV")

    def keys(staff=None):
        ctx = TodoContext.load(started, staff=staff)
        grouped = tournament_todo(started, staff=staff, ctx=ctx)
        return {item.key for items in grouped.values() for item in items}

    # League to-dos covered by a wizard step show once.
    shown = keys()
    assert "wizard:teams" in shown and "wizard:tables" in shown and "wizard:stages" in shown
    for part in ("fields", "teams", "plan"):
        assert f"league:{league.pk}:{part}" not in shown
    # V5-26: the covering wizard to-do is the host's, so a committee member keeps the league's.
    committee = staff_snapshot(make_caller("soccer.committee", started), started)
    host = staff_snapshot(make_caller("host", started), started)
    assert f"league:{league.pk}:teams" in keys(committee)
    assert f"league:{league.pk}:teams" not in keys(host)
    # A setup step to-do cannot be dismissed.
    response = host_client.post(_url("todo_dismiss", started), {"key": "wizard:teams"})
    assert response.status_code == 403
    assert not started.todo_dismissals.exists()
    # V5-12: a skipped step stays open in the to-do list, so the banner, the badge and the list
    # share one count.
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
    assert host_client.get(_url("dashboard", started)).context["wizard_open"] == len(listed)
    # Done steps hand the job back to the league's own item when it is still open.
    wizard.mark(started, "teams", wizard.DONE)
    started.refresh_from_db()
    assert f"league:{league.pk}:teams" in keys()
    assert f"league:{league.pk}:inspection" in keys()  # not covered by a step in 2a

    # V5-14: a committee member saving a page the cursor is on must not advance it.
    _at(started, "leagues")
    for role, moves in (("host", True), ("soccer.committee", False), ("scorer", False)):
        request = rf.get("/")
        request.user = make_caller(role, started)
        assert wizard.on_step(request, started, "leagues") is moves, role
    # V5-15: two tabs: the second tab's tournament object is older than the row.
    stale = Tournament.objects.get(pk=started.pk)
    wizard.mark(started, "people", wizard.DONE)  # another tab saved
    wizard.save_series_meta(stale, {"7": {"groups": 3}})
    fresh = Tournament.objects.get(pk=started.pk)
    assert wizard.status(fresh, "people") == wizard.DONE
    assert wizard.series_meta(fresh) == {"7": {"groups": 3}}
