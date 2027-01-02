"""The start page's site tasks: who sees them, acknowledging, and how an acknowledgement lapses
(``core.site_tasks``). The checks themselves have their own test files."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TodoDismissal
from core.setup import todo_rules
from core.setup.todo_rules import TodoKind
from core.site_tasks import SiteTask, lapse_solved, site_items, site_tasks
from core.tests.factories import TournamentFactory
from tests.helpers import get_home, site_rules

pytestmark = pytest.mark.django_db

KINDS = (
    TodoKind("fake", "A fake problem", site=True),
    TodoKind("fake_always", "A fake alarm", site=True, always="Must be seen."),
)
#: What this module's provider reports now; the tests set it.
OPEN: list[SiteTask] = []


def tasks(now, rules):
    return [item for item in OPEN if rules.on(item.step)]


@pytest.fixture(autouse=True)
def _only_this_provider(monkeypatch):
    monkeypatch.setattr("core.site_tasks.PROVIDERS", (__name__,))
    monkeypatch.setattr(todo_rules, "MODULES", (*todo_rules.MODULES, __name__))
    todo_rules.kinds.cache_clear()
    OPEN.clear()
    yield
    todo_rules.kinds.cache_clear()


def _task(key="fake:disk", covers=()):
    step, _, case = key.partition(":")
    return SiteTask(
        step=step,
        case=case,
        title=f"Problem {key}",
        action="Fix it.",
        url="/backups/",
        link_text="Backups",
        covers=covers,
    )


def _ack(client, item, route="core:site_task_ack"):
    """The Acknowledge (or Undo) of ``item`` as the page shows it."""
    return client.post(reverse(route), {"key": item.key, "case": list(item.keys)})


def _home(client):
    # From inside the site, so the start page does not send the caller to their landing page.
    return get_home(client)


def test_only_site_admins_see_the_site_tasks(client, admin_client, user):
    OPEN.append(_task())
    assert 'data-site-task="fake:disk"' in _home(admin_client).content.decode()
    client.force_login(user)
    assert 'data-site-task="fake:disk"' not in _home(client).content.decode()


@pytest.mark.parametrize(("step", "stays"), [("fake_always", True), ("fake", False)])
def test_acknowledging_marks_an_always_task_and_hides_any_other(admin_client, step, stays):
    OPEN.append(_task(f"{step}:disk"))
    _ack(admin_client, OPEN[0])

    (item,) = site_tasks(timezone.now())
    assert item.acked_by == "admin@example.test" and item.acked
    assert item.hidden is not stays
    assert ("data-site-tasks-hidden" in _home(admin_client).content.decode()) is not stays
    (todo,) = site_items(timezone.now())
    assert (todo.key, todo.title, todo.hint, todo.dismissed) == (
        item.key,
        item.title,
        item.action,
        True,
    )

    _ack(admin_client, OPEN[0], "core:site_task_undo")
    assert not TodoDismissal.objects.exists()


def test_a_new_case_brings_a_hidden_task_back_and_is_not_acknowledged_unseen(admin_client):
    shown = _task("fake", covers=("fake:1",))
    OPEN.append(shown)
    _ack(admin_client, shown)
    assert site_tasks(timezone.now())[0].hidden

    OPEN[0] = _task("fake", covers=("fake:1", "fake:2"))
    assert not site_tasks(timezone.now())[0].hidden
    _ack(admin_client, shown)  # a page loaded before the second case
    assert not TodoDismissal.objects.filter(key="fake:2").exists()


def test_the_acknowledgement_of_a_solved_problem_lapses(admin_client):
    OPEN.extend([_task("fake:disk"), _task("fake:mail")])
    for item in OPEN:
        _ack(admin_client, item)

    # Neither a tournament's row nor a key of no site task is touched.
    TodoDismissal.objects.create(tournament=TournamentFactory(), key="fake:gone")
    TodoDismissal.objects.create(key="other:gone")

    OPEN.pop()  # the mail problem is solved
    assert lapse_solved(timezone.now()) == 1
    assert sorted(TodoDismissal.objects.values_list("key", flat=True)) == [
        "fake:disk",
        "fake:gone",
        "other:gone",
    ]

    OPEN.append(_task("fake:mail"))  # and happens again
    assert not next(item for item in site_tasks(timezone.now()) if item.key == "fake:mail").acked


def test_a_kind_switched_off_by_the_site_admins_builds_no_item():
    OPEN.append(_task())
    site_rules("fake")
    assert site_tasks(timezone.now()) == []
