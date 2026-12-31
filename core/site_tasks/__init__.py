"""The site admins' tasks on the start page: problems of the whole site, not of one tournament.

Each provider module (``PROVIDERS``) returns the :class:`SiteTask` items whose problem exists
now; an item goes away by itself once the problem is solved. A site admin can fix the problem
or acknowledge it (:class:`core.models.SiteTaskAck`, shared by every site admin; its row shows
who and when). Acknowledging a ``persistent`` item only marks it: it stays on the list, because
without messages, backups or disk space every tournament is affected. Any other item is hidden
while every key in ``covers`` is acknowledged, so a new case of it (a new key) shows it again.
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
from datetime import datetime
from importlib import import_module

from core.activity.audit import audit_context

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
    #: Acknowledging marks it but never hides it.
    persistent: bool = False
    #: ``danger`` (the whole site is affected) or ``warn``.
    level: str = "warn"
    #: One key per case: the item is acknowledged while every one of them is. Empty: ``key``.
    covers: tuple[str, ...] = ()
    #: Which one of its kind, when there can be several (a disk, a tournament).
    case: str = ""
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
    def hidden(self) -> bool:
        return self.acked and not self.persistent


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
    from core.models import SiteTaskAck

    items = current_tasks(now)
    acks = {row.key: row for row in SiteTaskAck.objects.select_related("acked_by")}
    if not acks:
        return items
    result = []
    for item in items:
        rows = [acks.get(key) for key in item.keys]
        if all(rows):
            last = max(rows, key=lambda row: row.acked_at)
            user = last.acked_by
            name = (user.get_full_name() or user.email) if user else ""
            item = replace(item, acked_by=name, acked_at=last.acked_at)
        result.append(item)
    return result


def lapse_solved(now: datetime) -> int:
    """Delete the acknowledgements of solved problems, so that a problem comes back when it
    happens again. With nothing acknowledged it is one query."""
    from core.models import SiteTaskAck

    rows = list(SiteTaskAck.objects.all())
    if not rows:
        return 0
    steps = {row.key.split(":", 1)[0] for row in rows}
    open_keys = {key for item in current_tasks(now, steps) for key in item.keys}
    for module in _providers(steps):
        if hasattr(module, "unchecked"):
            open_keys |= module.unchecked(now)
    solved = [row for row in rows if row.key not in open_keys]
    with audit_context(additional_data={"reason": "The problem is solved."}):
        for row in solved:
            row.delete()  # one by one, so each reaches the audit trail
    return len(solved)
