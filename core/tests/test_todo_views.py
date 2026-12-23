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


def test_the_to_do_list_is_for_staff_and_each_role_sees_its_own_rows(
    client_for, host_client, soccer
):
    """Slow: five role clients each fetch the league page and the dashboard."""

    body = host_client.get(_league_url(soccer)).content.decode()
    assert 'id="todo-panel"' in body
    assert "Add the teams" in body
    # Needed vs optional are words, not only colours; an open row's state is the list it sits in.
    assert ">Needed<" in body and ">Optional<" in body and ">To do<" not in body
    assert 'class="page-actions"' in body
    for role in ("anon", "viewer"):
        assert "todo-panel" not in client_for(role).get(_league_url(soccer)).content.decode()
    # A scorekeeper sees only their items, and has no next step to take.
    inspector = client_for("soccer.inspector")
    body = inspector.get(_league_url(soccer)).content.decode()
    assert "Add the teams" not in body and "Ask an organizer" not in body
    assert 'class="page-actions"' not in body
    # A committee sees the rest too, muted.
    body = client_for("soccer.committee").get(_league_url(soccer)).content.decode()
    assert "Add the teams" in body and "Referees with availability" in body
    # The dashboard list is for staff with something to do.
    for role in ("anon", "viewer", "referee"):
        body = client_for(role).get(_dashboard(soccer.tournament)).content.decode()
        assert "todo-dashboard" not in body, role
    assert "Add the teams" not in inspector.get(_dashboard(soccer.tournament)).content.decode()
    # An archived tournament's list is read-only: no dismiss link, no next step.
    soccer.tournament.is_archived = True
    soccer.tournament.save()
    body = host_client.get(_league_url(soccer)).content.decode()
    assert "Archived: read-only" in body
    assert "todo_dismiss" not in body and "/todo/dismiss/" not in body
    assert "btn-primary page-actions-primary" not in body
    assert "Archived: read-only, no next step." in body


# --- dismiss and undo ----------------------------------------------------------------------


def _bar(body):
    start = body.index('class="page-actions"')
    return body[start : body.index("</div>", start)]


def test_a_host_dismisses_and_undoes_a_to_do(client_for, host_client, soccer):
    """Slow: about 30 requests through one dismiss and undo flow."""

    from auditlog.models import LogEntry

    from core.tests.factories import TeamFactory

    url = _league_url(soccer)
    response = _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer), next=url)
    assert response.status_code == 302 and response["Location"] == url
    row = TodoDismissal.objects.get()
    assert (row.tournament, row.key, row.dismissed_by.is_superuser) == (
        soccer.tournament,
        _key(soccer),
        False,
    )
    assert LogEntry.objects.filter(object_repr__contains=_key(soccer)).exists()
    body = host_client.get(url).content.decode()
    assert "Dismissed (1)" in body and "Done (" not in body and "todo-dismissed" in body
    section = body[body.index("Dismissed (1)") :]
    assert "Add the teams" in section and "Undo" in section
    _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert TodoDismissal.objects.count() == 1, "dismissing twice is a no-op"
    _post(host_client, "todo_restore", soccer.tournament, key=_key(soccer))
    assert not TodoDismissal.objects.exists()
    assert "Dismissed (" not in host_client.get(url).content.decode()

    assert _post(host_client, "todo_dismiss", soccer.tournament, key="nope").status_code == 400
    response = _post(
        host_client, "todo_dismiss", soccer.tournament, key=_key(soccer), next="https://evil.test/"
    )
    assert response["Location"] == _dashboard(soccer.tournament), "next stays on this site"
    _post(host_client, "todo_restore", soccer.tournament, key=_key(soccer))

    # The bottom bar offers the next step; dismissing the first moves Next on to the following one.
    bar = _bar(host_client.get(url).content.decode())
    assert bar.count("btn-primary") == 1 and "Referees with availability" in bar
    _post(host_client, "todo_dismiss", soccer.tournament, key="tournament:referees")
    assert "Referees with availability" not in _bar(host_client.get(url).content.decode())
    _post(host_client, "todo_restore", soccer.tournament, key="tournament:referees")

    # A stale dismissal can only be cleared by a host.
    stale = "league:99999:teams"
    TodoDismissal.objects.create(tournament=soccer.tournament, key=stale)
    committee = client_for("soccer.committee")
    assert _post(committee, "todo_restore", soccer.tournament, key=stale).status_code == 403
    assert _post(host_client, "todo_restore", soccer.tournament, key=stale).status_code == 302
    assert not TodoDismissal.objects.exists()

    # A done item cannot be dismissed.
    TeamFactory(league=soccer)
    _post(host_client, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert not TodoDismissal.objects.exists()


@pytest.fixture
def rescue(public_tournament):
    # An order far above the factory sequence, which can reach a small fixed one (flaky).
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(
        tournament=public_tournament, abbrev="RL", name="Line", league_type="rescue", order=30_000
    )
    provision_rescue_league(league, "line")
    return league


def test_a_committee_dismisses_only_in_its_own_sport(client_for, host_client, soccer, rescue):
    """Slow: three role clients and a provisioned Rescue league."""

    committee = client_for("soccer.committee")
    response = _post(committee, "todo_dismiss", soccer.tournament, key=_key(soccer))
    assert response.status_code == 302
    assert TodoDismissal.objects.get().dismissed_by is not None
    url = _league_url(soccer)
    body = committee.get(url).content.decode()
    assert "Dismissed (1)" in body and "Undo" in body and "/todo/dismiss/" in body
    assert _post(committee, "todo_restore", soccer.tournament, key=_key(soccer)).status_code == 302
    assert not TodoDismissal.objects.exists()
    # Rescue items are not its business: no row on the dashboard, and 403 on dismiss and undo.
    dash = committee.get(_dashboard(soccer.tournament)).content.decode()
    assert 'title="Soccer">SO</span>' in dash
    assert 'title="Line">RL</span>' not in dash
    assert _post(committee, "todo_dismiss", rescue.tournament, key=_key(rescue)).status_code == 403
    assert not TodoDismissal.objects.exists()
    TodoDismissal.objects.create(tournament=rescue.tournament, key=_key(rescue))
    assert _post(committee, "todo_restore", rescue.tournament, key=_key(rescue)).status_code == 403
    assert TodoDismissal.objects.count() == 1
    # A rescue committee may dismiss in a rescue league.
    TodoDismissal.objects.all().delete()
    rescue_committee = client_for("rescue.committee")
    response = _post(rescue_committee, "todo_dismiss", rescue.tournament, key=_key(rescue))
    assert response.status_code == 302
    assert TodoDismissal.objects.filter(key=_key(rescue)).exists()
    # Items no league owns stay host-only.
    key = "tournament:referees"
    assert _post(committee, "todo_dismiss", soccer.tournament, key=key).status_code == 403
    assert _post(host_client, "todo_dismiss", soccer.tournament, key=key).status_code == 302
    assert _post(committee, "todo_restore", soccer.tournament, key=key).status_code == 403


# --- the dashboard ---------------------------------------------------------------------------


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


def test_the_dashboard_lists_every_league_in_one_card_and_folds_what_is_done(
    host_client, public_tournament, monkeypatch
):
    """Slow: four dashboard renders with a real and three stubbed to-do lists."""

    s1 = LeagueFactory(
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

    import core.views.tournament as views

    ctx = TodoContext.load(public_tournament, staff=StaffSnapshot(everything=True))

    def dashboard(groups):
        monkeypatch.setattr(views, "tournament_todo", lambda *a, **k: groups)
        return host_client.get(_dashboard(public_tournament)).content.decode()

    # The list leaves the dashboard when nothing is open anywhere.
    body = dashboard(
        {None: _items(ctx, None, True, 1, "wide"), s1: _items(ctx, s1, True, 5, "own")}
    )
    assert "todo-dashboard" not in body
    # Done items collapse to a summary.
    body = dashboard({s1: [*_items(ctx, s1, True, 3, "done"), *_items(ctx, s1, False, 1, "open")]})
    assert "Done (3)" in body
    # One list: the done shared tasks go to its Done fold, the open count is the league's.
    body = dashboard(
        {None: _items(ctx, None, True, 2, "wide"), s1: _items(ctx, s1, False, 3, "own")}
    )
    assert "Everything is done" not in body
    assert '<span class="pill mute">3 open</span>' in body
    assert "Done (2)" in body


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
    """Slow: about ten dashboard renders over one stubbed to-do list."""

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
    # No league turns the switch back on.
    keys, todo_filter, body = filtered.get(league=NO_LEAGUE, wide="off")
    assert keys == ["wide0"]
    assert todo_filter["wide_on"]
    assert 'name="wide" value="on" id="todo-wide" checked' in body
    # All volunteer to-dos ignores the league filter and says so.
    keys, todo_filter, body = filtered.get(league=s1, wide="off", todo=ALL)
    assert keys == [VOLUNTEER]
    assert todo_filter["every_note"]
    assert "data-todo-every" in body
    _, todo_filter, body = filtered.get(league=s1)
    assert not todo_filter["every_note"] and "data-todo-every" not in body
    # The filter offers no OnStage league.
    _, todo_filter, _ = filtered.get()
    offered = {
        str(value)
        for choice in todo_filter["league_choices"]
        for value, _ in (choice[1] if isinstance(choice[1], list) else [choice])
    }
    assert {s1, str(filtered.rl.pk), NO_LEAGUE} <= offered
    assert str(filtered.onstage.pk) not in offered


# --- Enter results builds only what it needs ----------------------------------------------


def _results_url(tournament):
    return reverse("soccer:results_entry", kwargs={"slug": tournament.slug})


def test_enter_results_builds_only_the_to_dos_it_needs(host_client, soccer, monkeypatch):
    """Slow: three results pages for three different roles."""

    calls = []
    real = TodoContext.load.__func__

    def spy(cls, *args, **kwargs):
        calls.append(kwargs)
        return real(cls, *args, **kwargs)

    monkeypatch.setattr(TodoContext, "load", classmethod(spy))
    assert host_client.get(_results_url(soccer.tournament)).status_code == 200
    assert calls and all(call.get("setup") is False for call in calls)
    assert all(call.get("leagues") == [soccer] for call in calls)
    calls.clear()
    # W-1: filtering to one league must not offer another league's next step.
    other = LeagueFactory(tournament=soccer.tournament, league_type=soccer.league_type)
    response = host_client.get(_results_url(soccer.tournament), {"league": other.abbrev})
    assert response.status_code == 200
    assert calls and all(call.get("leagues") == [other] for call in calls)

    # Someone who enters results but may not edit the schedule gets no to-do list. No built-in
    # role is that (the committee holds both), so a test-only role stands in.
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
