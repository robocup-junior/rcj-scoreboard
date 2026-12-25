"""What an inspection that is being deleted goes with (its team, robot or match/run).

Robots, teams and the occasions of each sport being deleted right now are collected here, so
that the audit entry of an inspection removed with one of them can say which. Django sends every
pre_delete of a deletion before any post_delete, but deletes a nullable-FK child such as an
inspection's match after its parent, so the parent's own post_delete is too early to forget it:
the set is dropped when every instance of the deletion has had its post_delete.

``track`` adds the occasion model of a sport (soccer: "match", rescue: "run").
"""

from __future__ import annotations

from contextvars import ContextVar

from django.core.signals import request_finished
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver

from core.models import Team
from inspection.models import Inspection, Robot
from inspection.sports import hooks_of_key

_REMOVING: ContextVar[dict | None] = ContextVar("inspection_removing", default=None)
_KINDS: dict[type, str] = {Team: "team", Robot: "robot"}


def _begin(sender, instance, **kwargs):
    pending = _REMOVING.get()
    if pending is None:
        pending = {"open": 0}
        _REMOVING.set(pending)
    pending["open"] += 1
    if sender is Inspection:  # the parents are all still there now; they may not be later
        # Kept by pk: its measurement and condition entries load their own copy of it.
        pending.setdefault("inspection_team", {})[instance.pk] = instance.robot.team_id
    elif sender in _KINDS:
        pending.setdefault(_KINDS[sender], set()).add(instance.pk)


def _end(sender, instance, **kwargs):
    pending = _REMOVING.get()
    if pending is not None:
        pending["open"] -= 1
        if pending["open"] <= 0:
            _REMOVING.set(None)


def _connect(sender) -> None:
    # Connected per sender, never for every model: a receiver without a sender makes Django load
    # whole rows of each cascaded model, which breaks migration tests' historical-model deletes.
    pre_delete.connect(
        _begin, sender=sender, dispatch_uid=f"inspection_removal_begin_{sender.__name__}"
    )
    post_delete.connect(
        _end, sender=sender, dispatch_uid=f"inspection_removal_end_{sender.__name__}"
    )


def track(model, kind: str) -> None:
    """Track deletions of ``model``, whose rows are the occasions of ``kind``."""
    _KINDS[model] = kind
    _connect(model)


for _sender in (Team, Robot, Inspection):
    _connect(_sender)


@receiver(request_finished, dispatch_uid="inspection_removal_reset")
def _reset(sender, **kwargs):
    _REMOVING.set(None)  # a deletion that failed half-way must not label a later one


def removed_with(inspection) -> str | None:
    """What an inspection that is being deleted goes with: its team, robot, match or run. Its
    measurement and condition lines go with the same."""
    pending = _REMOVING.get()
    if not pending:
        return None
    if pending.get("inspection_team", {}).get(inspection.pk) in pending.get("team", ()):
        return "team"
    if inspection.robot_id in pending.get("robot", ()):
        return "robot"
    kind = hooks_of_key(inspection.occasion)
    if kind is not None and kind.pk(inspection.occasion) in pending.get(kind.noun, ()):
        return kind.noun
    return None
