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

    assert _post(host_client, "todo_dismiss", soccer.tournament, key="nope").status_code == 400
    response = _post(
        host_client, "todo_dismiss", soccer.tournament, key=_key(soccer), next="https://evil.test/"
    )
    assert response["Location"] == _dashboard(soccer.tournament), "next stays on this site"
    _post(host_client, "todo_restore", soccer.tournament, key=_key(soccer))

    # The bottom bar offers the next step (dismissing moves Next on: test_todo's next_step).
    bar = _bar(host_client.get(url).content.decode())
    assert bar.count("btn-primary") == 1 and "Referees with availability" in bar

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


def test_a_site_admins_acknowledgement_is_no_hosts_dismissal(host_client, soccer):
    TodoDismissal.objects.create(key=_key(soccer))  # a row without a tournament
    assert "Dismissed (1)" not in host_client.get(_league_url(soccer)).content.decode()


@pytest.fixture
def rescue(public_tournament):
    # An order far above the factory sequence, which can reach a small fixed one (flaky).
    from rescue.league_provisioning import provision_rescue_league

    league = LeagueFactory(
        tournament=public_tournament, abbrev="RL", name="Line", league_type="rescue", order=30_000
    )
    provision_rescue_league(league, "line")
    return league


# --- the dashboard ---------------------------------------------------------------------------


def _items(ctx, league, done, n, prefix):
    return [
        ctx.item(
            step="teams",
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
        step="teams",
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
    """Slow: seven dashboard renders over one stubbed to-do list."""

    s1 = str(filtered.s1.pk)
    keys, todo_filter, body = filtered.get(league=s1)
    assert set(keys) == {"wide0", "own0"}
    assert "2 of 3 open to-dos" in body
    assert not todo_filter["every_note"] and "data-todo-every" not in body
    keys, _, _ = filtered.get(league=s1, wide="off")
    assert keys == ["own0"]
    keys, _, _ = filtered.get(league=str(filtered.rl.pk), wide="off")
    assert keys == [VOLUNTEER]
    keys, todo_filter, _ = filtered.get(wide="off")
    assert set(keys) == {VOLUNTEER, "own0"}
    assert not todo_filter["wide_on"]
    # The filter offers no OnStage league.
    offered = {
        str(value)
        for choice in todo_filter["league_choices"]
        for value, _ in (choice[1] if isinstance(choice[1], list) else [choice])
    }
    assert {s1, str(filtered.rl.pk), NO_LEAGUE} <= offered
    assert str(filtered.onstage.pk) not in offered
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


# --- Enter results builds only what it needs ----------------------------------------------
