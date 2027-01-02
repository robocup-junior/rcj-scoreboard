"""The site admins' tasks on the start page: problems of the whole site, not of one tournament.

Each provider module (``PROVIDERS``) returns the :class:`SiteTask` items whose problem exists
now; an item goes away by itself once the problem is solved. A site admin can fix the problem
or acknowledge it (a :class:`core.models.TodoDismissal` without a tournament, shared by every
site admin; its row shows who and when). Acknowledging an item of a kind with
``TodoKind.always`` only marks it: it stays on the list, because without messages, backups or
disk space every tournament is affected. Any other item is hidden while every key in ``covers``
is acknowledged, so a new case of it (a new key) shows it again. An item with ``ack_lasts``
(late backups) shows again once its acknowledgement is that old and the problem is still there.
Once a problem is solved its acknowledgement lapses (``lapse_solved``, run by the scheduler's
pass), so the same problem comes back when it happens again. Every key starts with the step of
its kind (``disk_full:/backups``), so the pass asks only the providers of what is acknowledged.
A provider may also name the keys this process cannot check (``unchecked(now)``, such as a
disk the scheduler's container does not mount): their acknowledgements stay.

Only site admins see these items: nobody else may learn about the disk, the backups or the mail
server.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from importlib import import_module
from typing import TYPE_CHECKING

from core.activity.audit import audit_context

if TYPE_CHECKING:
    from core.setup.todo import TodoItem

#: The modules with a ``tasks(now) -> list[SiteTask]``, in the order their items are listed.
PROVIDERS = (
    "core.site_tasks.messages",
    "core.site_tasks.server",
    "core.site_tasks.timed_work",
    "core.site_tasks.tournaments",
)


@dataclass(frozen=True)
class SiteTask:
    #: Its kind (``TodoKind.step``): its settings, and the start of every key.
    step: str
    #: One line: what is wrong.
    title: str
    #: One line: what to do.
    action: str
    url: str
    link_text: str
    #: ``danger`` (the whole site is affected) or ``warn``.
    level: str = "warn"
    #: One key per case: the item is acknowledged while every one of them is. Empty: ``key``.
    covers: tuple[str, ...] = ()
    #: Which one of its kind, when there can be several (a disk, a tournament).
    case: str = ""
    #: How long an acknowledgement counts while the problem goes on; None: as long as it does.
    ack_lasts: timedelta | None = None
    acked_by: str = field(default="", compare=False)
    acked_at: datetime | None = field(default=None, compare=False)

    @property
    def key(self) -> str:
        """Stable across page loads; the acknowledgement is stored under ``keys``."""
        return f"{self.step}:{self.case}" if self.case else self.step

    @property
    def keys(self) -> tuple[str, ...]:
        return self.covers or (self.key,)

    @property
    def acked(self) -> bool:
        return self.acked_at is not None

    @property
    def stays(self) -> bool:
        """Acknowledging marks it but never hides it: its kind is ``always`` on."""
        from core.setup.todo_rules import kind_of

        return bool(kind_of(self.step).always)

    @property
    def hidden(self) -> bool:
        return self.acked and not self.stays


def _providers(steps=None):
    """The provider modules; with ``steps``, only those with one of these kinds."""
    modules = [import_module(path) for path in PROVIDERS]
    if steps is None:
        return modules
    return [module for module in modules if {kind.step for kind in module.KINDS} & steps]


def current_tasks(now: datetime, steps=None) -> list[SiteTask]:
    """Every item whose problem exists now, without acknowledgements; with ``steps``, only from
    the providers of those kinds. A provider builds no item for a kind the site's rules switch
    off (``rules.on``)."""
    from core.setup.todo_rules import TodoRules

    site_rules = TodoRules.load(None)
    items = []
    for module in _providers(steps):
        items.extend(module.tasks(now, site_rules))
    return items


def site_tasks(now: datetime) -> list[SiteTask]:
    """The items with their acknowledgements: who acknowledged the last of their keys, and when."""
    from core.models import TodoDismissal

    items = current_tasks(now)
    by_key = {
        row.key: row
        for row in TodoDismissal.objects.filter(tournament=None).select_related("dismissed_by")
    }
    if not by_key:
        return items
    result = []
    for item in items:
        rows = [by_key.get(key) for key in item.keys]
        if all(rows):
            last = max(rows, key=lambda row: row.dismissed_at)
            user = last.dismissed_by
            name = (user.get_full_name() or user.email) if user else ""
            item = replace(item, acked_by=name, acked_at=last.dismissed_at)
        result.append(item)
    return result


def site_items(now: datetime) -> list[TodoItem]:
    """The current site tasks as to-do items, ``dismissed`` when acknowledged (also those that
    stay on the start page). Needs no request. Called from the scheduler's container, which has
    no ``/backups`` mount, it cannot report the backup disk."""
    from core.setup.todo import TodoItem

    return [
        TodoItem(
            key=task.key,
            league=None,
            stage=None,
            phase=0,
            title=task.title,
            hint=task.action,
            url=task.url,
            cap=None,
            due=None,
            done=False,
            required=True,
            step=task.step,
            covers=task.covers,
            dismissed=task.acked,
        )
        for task in site_tasks(now)
    ]


def lapse_solved(now: datetime) -> int:
    """Delete the acknowledgements of solved problems, so that a problem comes back when it
    happens again, and those older than their item's ``ack_lasts``. Returns how many.
    Only rows without a tournament whose key is of a site task's kind. With nothing acknowledged
    it is one query."""
    # PR #965 lapses the tournaments' dismissals itself; merging the two branches joins them.
    from core.models import TodoDismissal

    rows = list(TodoDismissal.objects.filter(tournament=None))
    if not rows:
        return 0
    site_steps = {kind.step for module in _providers() for kind in module.KINDS}
    rows = [row for row in rows if row.key.split(":", 1)[0] in site_steps]
    if not rows:
        return 0
    steps = {row.key.split(":", 1)[0] for row in rows}
    items = current_tasks(now, steps)
    open_keys = {key for item in items for key in item.keys}
    lasts = {key: item.ack_lasts for item in items if item.ack_lasts for key in item.keys}
    for module in _providers(steps):
        if hasattr(module, "unchecked"):
            open_keys |= module.unchecked(now)
    solved = [row for row in rows if row.key not in open_keys]
    ran_out = [row for row in rows if row.key in lasts and row.dismissed_at < now - lasts[row.key]]
    for reason, gone in (
        ("The problem is solved.", solved),
        ("The acknowledgement ran out.", ran_out),
    ):
        with audit_context(additional_data={"reason": reason}):
            for row in gone:
                row.delete()  # one by one, so each reaches the audit trail
    return len(solved) + len(ran_out)
