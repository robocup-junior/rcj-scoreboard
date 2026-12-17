"""The to-do panels, the dashboard list and dismiss / undo (#386)."""

from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import TodoDismissal
from core.people.todo import ALL
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext
from core.tests.factories import LeagueFactory
from core.views.tournament import NO_LEAGUE

pytestmark = pytest.mark.django_db


@pytest.fixture
def soccer(public_tournament):
    return LeagueFactory(
        tournament=public_tournament, abbrev="SO", name="Soccer", league_type="soccer"
    )


def _league_url(league):
    return reverse(
        "tournament:league_detail", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def _post(client, name, tournament, **data):
    return client.post(reverse(f"tournament:{name}", kwargs={"slug": tournament.slug}), data)


def _key(soccer, step="teams"):
    return f"league:{soccer.pk}:{step}"


# --- the league page ---------------------------------------------------------------------


def test_league_page_lists_what_is_left_with_text_labels(host_client, soccer):
    body = host_client.get(_league_url(soccer)).content.decode()
    assert 'id="todo-panel"' in body
    assert "Add the teams" in body
    # Needed vs optional and the state are words, not only colours.
    assert ">Needed<" in body and ">Optional<" in body
    # An open row says Needed or Optional only; its state is the list it sits in.
    assert ">To do<" not in body
    assert "Before the tournament" in body


@pytest.mark.parametrize("role", ["anon", "viewer"])
def test_league_page_hides_the_list_from_non_staff(client_for, soccer, role):
    body = client_for(role).get(_league_url(soccer)).content.decode()
    assert "todo-panel" not in body


def test_a_scorekeeper_sees_only_their_items(client_for, soccer):
    body = client_for("soccer.inspector").get(_league_url(soccer)).content.decode()
    assert "Add the teams" not in body
    assert "Ask an organizer" not in body


def test_a_committee_sees_the_rest_muted_with_ask_a_host(client_for, soccer):
    body = client_for("soccer.committee").get(_league_url(soccer)).content.decode()
    assert "Add the teams" in body
    assert "Referees with availability" in body


def test_archived_tournament_list_is_read_only(host_client, soccer):
    soccer.tournament.is_archived = True
    soccer.tournament.save()
    body = host_client.get(_league_url(soccer)).content.decode()
    assert "Archived: read-only" in body
    assert "todo_dismiss" not in body and "/todo/dismiss/" not in body


# --- dismiss and undo ----------------------------------------------------------------------


def test_dismissed_items_leave_open_and_get_their_own_section(host_client, soccer):
    url = _league_url(soccer)
    response = _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer), next=url)
    assert response.status_code == 302 and response["Location"] == url
    row = TodoDismissal.objects.get()
    assert (row.tournament, row.key, row.dismissed_by.is_superuser) == (
        soccer.tournament,
        _key(soccer),
        False,
    )
    body = host_client.get(url).content.decode()
    assert "Dismissed (1)" in body
    assert "Done (" not in body
    section = body[body.index("Dismissed (1)") :]
    assert "Add the teams" in section
    assert "Undo" in section
    assert "todo-dismissed" in body


def test_undo_puts_the_item_back(host_client, soccer):
    _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer))
    _post(host_client, "todo_restore", soccer.tournament, key=_key(soccer))
    assert not TodoDismissal.objects.exists()
    assert "Dismissed (" not in host_client.get(_league_url(soccer)).content.decode()


def test_dismissing_twice_is_a_no_op(host_client, soccer):
    for _ in range(2):
        _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert TodoDismissal.objects.count() == 1


def test_unknown_keys_are_refused(host_client, soccer):
    assert _post(host_client, "todo_dismiss", soccer.tournament, key="nope").status_code == 400
    assert not TodoDismissal.objects.exists()


def test_a_done_item_cannot_be_dismissed(host_client, soccer):
    from core.tests.factories import TeamFactory

    TeamFactory(league=soccer)
    _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert not TodoDismissal.objects.exists()


def test_next_must_stay_on_this_site(host_client, soccer):
    response = _post(
        host_client, "todo_dismiss", soccer.tournament, key=_key(soccer), next="https://evil.test/"
    )
    assert response["Location"] == _dashboard(soccer.tournament)


@pytest.fixture
def rescue(public_tournament):
    # An order far above the factory sequence, which can reach a small fixed one (flaky).
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(
        tournament=public_tournament, abbrev="RL", name="Line", league_type="rescue", order=30_000
    )
    provision_rescue_league(league, "line")
    return league


def test_a_committee_dismisses_and_undoes_in_its_own_sport(client_for, soccer):
    committee = client_for("soccer.committee")
    response = _post(committee, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert response.status_code == 302
    assert TodoDismissal.objects.get().dismissed_by is not None
    body = committee.get(_league_url(soccer)).content.decode()
    assert "Dismissed (1)" in body and "Undo" in body
    assert _post(committee, "todo_restore", soccer.tournament, key=_key(soccer)).status_code == 302
    assert not TodoDismissal.objects.exists()


def test_a_rescue_committee_dismisses_in_rescue_leagues(client_for, rescue):
    response = _post(
        client_for("rescue.committee"), "todo_dismiss", rescue.tournament, key=_key(rescue)
    )
    assert response.status_code == 302
    assert TodoDismissal.objects.filter(key=_key(rescue)).exists()


@pytest.mark.parametrize(
    ("role", "other"), [("soccer.committee", "rescue"), ("rescue.committee", "soccer")]
)
def test_a_committee_cannot_dismiss_or_undo_in_another_sport(
    client_for, soccer, rescue, role, other
):
    league = rescue if other == "rescue" else soccer
    client = client_for(role)
    assert _post(client, "todo_dismiss", league.tournament, key=_key(league)).status_code == 403
    assert not TodoDismissal.objects.exists()
    TodoDismissal.objects.create(tournament=league.tournament, key=_key(league))
    assert _post(client, "todo_restore", league.tournament, key=_key(league)).status_code == 403
    assert TodoDismissal.objects.count() == 1


def test_items_no_league_owns_stay_host_only(client_for, host_client, soccer):
    key = "tournament:referees"
    assert (
        _post(
            client_for("soccer.committee"), "todo_dismiss", soccer.tournament, key=key
        ).status_code
        == 403
    )
    assert _post(host_client, "todo_dismiss", soccer.tournament, key=key).status_code == 302
    assert (
        _post(
            client_for("soccer.committee"), "todo_restore", soccer.tournament, key=key
        ).status_code
        == 403
    )


def test_a_committee_sees_dismiss_buttons_only_where_it_may_act(client_for, soccer, rescue):
    client = client_for("soccer.committee")
    soccer_body = client.get(_league_url(soccer)).content.decode()
    assert "/todo/dismiss/" in soccer_body
    # Rescue items are not its business: no row, and no link the pages would refuse.
    dash = client.get(_dashboard(soccer.tournament)).content.decode()
    assert 'title="Soccer">SO</span>' in dash
    assert 'title="Line">RL</span>' not in dash


def test_dismissals_are_logged(host_client, soccer):
    from auditlog.models import LogEntry

    _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert LogEntry.objects.filter(object_repr__contains=_key(soccer)).exists()


# --- the dashboard ---------------------------------------------------------------------------


def test_dashboard_lists_every_league_in_one_card_with_tags(host_client, public_tournament):
    LeagueFactory(
        tournament=public_tournament, abbrev="S1", name="First", league_type="soccer", order=1
    )
    LeagueFactory(
        tournament=public_tournament, abbrev="RL", name="Line", league_type="rescue", order=2
    )
    body = host_client.get(_dashboard(public_tournament)).content.decode()
    assert 'id="todo-dashboard"' in body
    assert body.count('<details class="panel card-block" id="todo-all"') == 1
    tags = [
        '<span class="pill todo-league-tag">Whole tournament</span>',
        '<span class="pill accent todo-league-tag" title="First">S1</span>',
        '<span class="pill accent todo-league-tag" title="Line">RL</span>',
    ]
    positions = [body.index(tag) for tag in tags]
    assert positions == sorted(positions)  # shared items first, then each league in order
    assert "Open league" not in body and "data-todo-league" not in body
    assert 'name="league"' in body and 'name="wide"' in body


@pytest.mark.parametrize("role", ["anon", "viewer", "referee", "soccer.inspector"])
def test_dashboard_list_is_for_staff_with_something_to_do(client_for, public_tournament, role):
    LeagueFactory(tournament=public_tournament, league_type="soccer")
    body = client_for(role).get(_dashboard(public_tournament)).content.decode()
    if role == "soccer.inspector":
        assert "Add the teams" not in body
    else:
        assert "todo-dashboard" not in body


def test_done_items_collapse_to_a_summary_and_the_list_leaves_when_all_done(
    host_client, public_tournament, monkeypatch
):
    league = LeagueFactory(tournament=public_tournament, league_type="soccer")
    ctx = TodoContext.load(public_tournament, staff=StaffSnapshot(everything=True))

    def make(done, n):
        return [
            ctx.item(
                key=f"k{i}",
                league=league,
                stage=None,
                phase=i,
                title=f"Thing {i}",
                hint="",
                url=None,
                cap=None,
                required=True,
                due=None,
                done=done,
            )
            for i in range(n)
        ]

    import core.views.tournament as views

    everything_done = {league: make(True, 5)}
    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: everything_done)
    assert "todo-dashboard" not in host_client.get(_dashboard(public_tournament)).content.decode()
    mixed = {league: [*make(True, 3), *make(False, 1)[:1]]}
    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: mixed)
    body = host_client.get(_dashboard(public_tournament)).content.decode()
    assert "Done (3)" in body


def _items(ctx, league, done, n, prefix):
    return [
        ctx.item(
            key=f"{prefix}{i}",
            league=league,
            stage=None,
            phase=i,
            title=f"{prefix} {i}",
            hint="",
            url=None,
            cap=None,
            required=True,
            due=None,
            done=done,
        )
        for i in range(n)
    ]


def test_finished_tournament_wide_tasks_fold_beside_open_league_tasks(
    host_client, public_tournament, monkeypatch
):
    """One list: the done shared tasks go to its Done fold, the open count is the league's."""
    league = LeagueFactory(tournament=public_tournament, league_type="soccer", name="Soccer Vision")
    ctx = TodoContext.load(public_tournament, staff=StaffSnapshot(everything=True))
    groups = {
        None: _items(ctx, None, True, 2, "wide"),
        league: _items(ctx, league, False, 3, "own"),
    }
    import core.views.tournament as views

    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: groups)
    body = host_client.get(_dashboard(public_tournament)).content.decode()
    assert "Everything is done" not in body
    assert '<span class="pill mute">3 open</span>' in body
    assert "Done (2)" in body


def test_everything_is_done_only_when_nothing_is_open_anywhere(
    host_client, public_tournament, monkeypatch
):
    """Nothing open anywhere: the panel leaves the dashboard; the league page keeps its line."""
    league = LeagueFactory(tournament=public_tournament, league_type="soccer")
    ctx = TodoContext.load(public_tournament, staff=StaffSnapshot(everything=True))
    groups = {None: _items(ctx, None, True, 1, "wide"), league: _items(ctx, league, True, 1, "own")}
    import core.views.tournament as views

    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: groups)
    body = host_client.get(_dashboard(public_tournament)).content.decode()
    assert "todo-dashboard" not in body


# --- the dashboard's League filter ----------------------------------------------------------------


@pytest.fixture
def filtered(host_client, public_tournament, monkeypatch):
    """A dashboard with a shared to-do, one of S1, a volunteer one counting for RL and nothing
    of the OnStage league; ``get(**query)`` -> ``(keys of the open rows, todo_filter, body)``."""
    s1 = LeagueFactory(tournament=public_tournament, abbrev="S1", league_type="soccer", order=1)
    rl = LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue", order=2)
    onstage = LeagueFactory(
        tournament=public_tournament, abbrev="OS", league_type="onstage", order=3
    )
    ctx = TodoContext.load(public_tournament, staff=StaffSnapshot(everything=True))
    volunteer = ctx.item(
        key=VOLUNTEER,
        done=False,
        league=None,
        leagues=(rl,),
        stage=None,
        phase=0,
        title="Application",
        hint="",
        url=None,
        cap=None,
        required=True,
        due=None,
    )
    groups = {
        None: [*_items(ctx, None, False, 1, "wide"), volunteer],
        s1: _items(ctx, s1, False, 1, "own"),
    }
    import core.views.tournament as views

    monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: groups)

    def get(**query):
        response = host_client.get(_dashboard(public_tournament), query)
        panel = response.context["todo_panel"]
        keys = [row.item.key for _, _, rows in panel.groups for row in rows] if panel else []
        return keys, response.context["todo_filter"], response.content.decode()

    return SimpleNamespace(get=get, s1=s1, rl=rl, onstage=onstage)


VOLUNTEER = "volunteers:applications:1"


def test_the_league_filter_keeps_the_leagues_ticked_and_the_switch_the_shared_to_dos(filtered):
    s1 = str(filtered.s1.pk)
    keys, todo_filter, body = filtered.get(league=s1)
    assert set(keys) == {"wide0", "own0"}
    assert "2 of 3 open to-dos" in body
    keys, _, _ = filtered.get(league=s1, wide="off")
    assert keys == ["own0"]
    keys, _, _ = filtered.get(league=str(filtered.rl.pk), wide="off")
    assert keys == [VOLUNTEER]
    keys, todo_filter, _ = filtered.get(wide="off")
    assert set(keys) == {VOLUNTEER, "own0"}
    assert not todo_filter["wide_on"]


def test_no_league_turns_the_switch_back_on(filtered):
    keys, todo_filter, body = filtered.get(league=NO_LEAGUE, wide="off")
    assert keys == ["wide0"]
    assert todo_filter["wide_on"]
    assert 'name="wide" value="on" id="todo-wide" checked' in body


def test_all_volunteer_to_dos_ignores_the_league_filter_and_says_so(filtered):
    keys, todo_filter, body = filtered.get(league=str(filtered.s1.pk), wide="off", todo=ALL)
    assert keys == [VOLUNTEER]
    assert todo_filter["every_note"]
    assert "data-todo-every" in body
    _, todo_filter, body = filtered.get(league=str(filtered.s1.pk))
    assert not todo_filter["every_note"] and "data-todo-every" not in body


def test_the_league_filter_offers_no_onstage_league(filtered):
    _, todo_filter, _ = filtered.get()
    offered = {
        str(value)
        for choice in todo_filter["league_choices"]
        for value, _ in (choice[1] if isinstance(choice[1], list) else [choice])
    }
    assert {str(filtered.s1.pk), str(filtered.rl.pk), NO_LEAGUE} <= offered
    assert str(filtered.onstage.pk) not in offered


# --- the Next button ---------------------------------------------------------------------------


def _bar(body):
    start = body.index('class="page-actions"')
    return body[start : body.index("</div>", start)]


def test_the_bottom_bar_offers_the_next_step_bottom_right(host_client, soccer):
    body = host_client.get(_league_url(soccer)).content.decode()
    bar = _bar(body)
    assert bar.count("btn-primary") == 1
    assert "Referees with availability" in bar
    # Dismissing the first step moves Next on to the following one.
    _post(host_client, "todo_dismiss", soccer.tournament, key="tournament:referees")
    assert "Referees with availability" not in _bar(
        host_client.get(_league_url(soccer)).content.decode()
    )


def test_no_next_button_for_someone_who_cannot_act(client_for, soccer):
    body = client_for("soccer.inspector").get(_league_url(soccer)).content.decode()
    assert 'class="page-actions"' not in body


def test_archived_has_no_next_button_and_says_so(host_client, soccer):
    soccer.tournament.is_archived = True
    soccer.tournament.save()
    body = host_client.get(_league_url(soccer)).content.decode()
    assert "btn-primary page-actions-primary" not in body
    assert "Archived: read-only, no next step." in body


def test_a_stale_dismissal_can_only_be_cleared_by_a_host(client_for, host_client, soccer):
    TodoDismissal.objects.create(tournament=soccer.tournament, key="league:99999:teams")
    committee = client_for("soccer.committee")
    assert (
        _post(committee, "todo_restore", soccer.tournament, key="league:99999:teams").status_code
        == 403
    )
    assert (
        _post(host_client, "todo_restore", soccer.tournament, key="league:99999:teams").status_code
        == 302
    )
    assert not TodoDismissal.objects.exists()


# --- Enter results builds only what it needs ----------------------------------------------


def _results_url(tournament):
    return reverse("soccer:results_entry", kwargs={"slug": tournament.slug})


def test_enter_results_loads_only_the_stage_steps(host_client, soccer, monkeypatch):
    calls = []
    real = TodoContext.load.__func__

    def spy(cls, *args, **kwargs):
        calls.append(kwargs)
        return real(cls, *args, **kwargs)

    monkeypatch.setattr(TodoContext, "load", classmethod(spy))
    assert host_client.get(_results_url(soccer.tournament)).status_code == 200
    assert calls and all(call.get("setup") is False for call in calls)
    assert all(call.get("leagues") == [soccer] for call in calls)


def test_enter_results_next_step_follows_the_league_filter(host_client, soccer, monkeypatch):
    # W-1: filtering to one league must not offer another league's next step.
    other = LeagueFactory(tournament=soccer.tournament, league_type=soccer.league_type)
    calls = []
    real = TodoContext.load.__func__

    def spy(cls, *args, **kwargs):
        calls.append(kwargs)
        return real(cls, *args, **kwargs)

    monkeypatch.setattr(TodoContext, "load", classmethod(spy))
    response = host_client.get(_results_url(soccer.tournament), {"league": other.abbrev})
    assert response.status_code == 200
    assert calls and all(call.get("leagues") == [other] for call in calls)


def test_enter_results_builds_no_todo_list_without_schedule_edit(soccer, monkeypatch):
    """Someone who enters results but may not edit the schedule gets no to-do list. No built-in
    role is that (the committee holds both), so a test-only role stands in."""
    from django.test import Client

    from core.roles import ROLES, Cap, Role, Sport
    from core.tests.factories import UserFactory
    from tests.helpers import give_permission

    role = Role(
        "soccer.test_scorer",
        Sport.SOCCER,
        "Scorer",
        "Test only: enters results, nothing else.",
        frozenset({Cap.RESULTS_ENTER, Cap.SCHEDULE_VIEW}),
    )
    monkeypatch.setitem(ROLES, role.key, role)
    user = UserFactory()
    give_permission(user, soccer.tournament, role.key)
    client = Client()
    client.force_login(user)

    def boom(*args, **kwargs):
        raise AssertionError("the to-do list was built without schedule edit")

    monkeypatch.setattr(TodoContext, "load", classmethod(boom))
    assert client.get(_results_url(soccer.tournament)).status_code == 200
