"""The start page's site tasks: who sees them, acknowledging, and how an acknowledgement lapses
(``core.site_tasks``). The checks themselves have their own test files."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import SiteTaskAck
from core.site_tasks import SiteTask, lapse_solved, site_tasks
from core.site_tasks.limits import SiteKind

pytestmark = pytest.mark.django_db

KINDS = (SiteKind("fake", "A fake problem"),)
#: What this module's provider reports now; the tests set it.
OPEN: list[SiteTask] = []


def tasks(now, rules):
    return list(OPEN) if rules.on("fake") else []


@pytest.fixture(autouse=True)
def _only_this_provider(monkeypatch):
    monkeypatch.setattr("core.site_tasks.PROVIDERS", (__name__,))
    OPEN.clear()


def _task(key="disk", persistent=False, covers=()):
    return SiteTask(
        key=key,
        title=f"Problem {key}",
        action="Fix it.",
        url="/backups/",
        link_text="Backups",
        persistent=persistent,
        level="danger" if persistent else "warn",
        covers=covers,
    )


def _home(client):
    # From inside the site, so the start page does not send the caller to their landing page.
    return client.get(reverse("core:home"), HTTP_REFERER="http://testserver/")


def test_only_site_admins_see_the_site_tasks(client, admin_client, user):
    OPEN.append(_task())
    assert 'data-site-task="disk"' in _home(admin_client).content.decode()
    client.force_login(user)
    assert 'data-site-task="disk"' not in _home(client).content.decode()


@pytest.mark.parametrize("persistent", [True, False])
def test_acknowledging_marks_a_persistent_task_and_hides_any_other(admin_client, persistent):
    OPEN.append(_task(persistent=persistent))
    admin_client.post(reverse("core:site_task_ack"), {"key": "disk"})

    (item,) = site_tasks(timezone.now())
    assert item.acked_by == "admin@example.test" and item.acked
    assert item.hidden is not persistent
    page = _home(admin_client).content.decode()
    assert ("data-site-tasks-hidden" in page) is not persistent

    admin_client.post(reverse("core:site_task_undo"), {"key": "disk"})
    assert not SiteTaskAck.objects.exists()


def test_a_new_case_brings_a_hidden_task_back(admin_client):
    OPEN.append(_task("questions", covers=("question:1",)))
    admin_client.post(reverse("core:site_task_ack"), {"key": "questions"})
    assert site_tasks(timezone.now())[0].hidden

    OPEN[0] = _task("questions", covers=("question:1", "question:2"))
    assert not site_tasks(timezone.now())[0].hidden


def test_the_acknowledgement_of_a_solved_problem_lapses(admin_client):
    OPEN.extend([_task("disk"), _task("mail")])
    for key in ("disk", "mail"):
        admin_client.post(reverse("core:site_task_ack"), {"key": key})

    OPEN.pop()  # the mail problem is solved
    assert lapse_solved(timezone.now()) == 1
    assert list(SiteTaskAck.objects.values_list("key", flat=True)) == ["disk"]

    OPEN.append(_task("mail"))  # and happens again
    assert not next(item for item in site_tasks(timezone.now()) if item.key == "mail").acked


def test_a_kind_switched_off_builds_no_item(monkeypatch):
    OPEN.append(_task())
    monkeypatch.setattr("core.site_tasks.limits.SiteRules.on", lambda self, name: False)
    assert site_tasks(timezone.now()) == []
