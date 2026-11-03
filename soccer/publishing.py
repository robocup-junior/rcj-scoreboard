"""Publishing Soccer matches (2026-11-03): one visibility per match, bulk actions over rounds.

Two levels only, internal and published (``core.visibility``). A round or stage is not a
stored state: publishing one is a bulk action over its matches, like unpublishing. The host UI
is a table of the stage's matches (``soccer.views.publish``) with checkboxes.

Rules, all in this module:

* Byes and cancelled matches are never published (nothing to tell anyone).
* A match without a start time may be published: teams see it under "to be scheduled", a
  planned round reads "not yet scheduled" (the host decides, nothing is refused).
* One ``UPDATE`` per action under the tournament lock; ``Match.version`` is not bumped
  (visibility is not result data, a bump would make live scoring see false conflicts). One
  audit entry per match is written with ``log_bulk``.
* ``published_at`` is the change marker: set on publish and republish, cleared on unpublish.
* The first publish in a tournament (and every later one, idempotently) queues the welcome
  mail of the host-recorded contacts (``core.notifications.optin.queue_pending_welcomes``).
* A match added to a round whose other matches are all published raises
  ``publish_prompt_pending``; the host answers "Publish this one too?" (``answer_prompt``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone

from core.archive import lock_tournament
from core.audit import log_bulk
from core.visibility import Visibility
from soccer.models import Match

PUBLISH = "publish"
UNPUBLISH = "unpublish"
REPUBLISH = "republish"
ACTIONS = (PUBLISH, UNPUBLISH, REPUBLISH)


@dataclass
class PublishResult:
    action: str
    changed: int = 0
    #: Selected matches that were skipped, ``"SF1: no start time yet"``.
    skipped: list[str] = field(default_factory=list)


def _update(rows, fields: dict, actor=None) -> None:
    """One UPDATE for ``rows`` and one audit entry per row (``update()`` skips the signals)."""
    rows = list(rows)
    if not rows:
        return
    before = {m.pk: {name: getattr(m, name) for name in fields} for m in rows}
    Match.objects.filter(pk__in=[m.pk for m in rows]).update(**fields)
    log_bulk(
        rows,
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes_for=lambda m: {
            name: [str(before[m.pk][name]), str(value)]
            for name, value in fields.items()
            if before[m.pk][name] != value
        },
    )


def rounds_of(stage) -> list[tuple[str, list[Match]]]:
    """``(title, matches)`` for each round (Swiss), group (round robin) or knockout round of
    the stage's non-bye matches. The same grouping as the stage progress board."""
    from soccer.views.progress import _sections

    matches = list(
        Match.objects.filter(stage=stage, is_bye=False)
        .select_related("stage_round", "home_team", "away_team", "field")
        .order_by("sequence", "id")
    )
    return _sections(stage, matches)


def _skip_reason(match) -> str:
    if match.is_bye:
        return "a bye"
    if match.status == Match.Status.CANCELLED:
        return "cancelled"
    return ""


def _label(match) -> str:
    return match.code.partition(":")[2] or match.code


def set_visibility(tournament, match_ids, action: str, *, actor=None, stage=None) -> PublishResult:
    """Publish, unpublish or republish the selected matches of ``tournament``."""
    if action not in ACTIONS:
        raise ValueError(f"unknown publishing action {action!r}")
    result = PublishResult(action=action)
    now = timezone.now()
    with transaction.atomic():
        lock_tournament(tournament.pk)
        rows = Match.objects.select_for_update(of=("self",)).filter(
            pk__in=list(match_ids), stage__league__tournament=tournament
        )
        if stage is not None:
            rows = rows.filter(stage=stage)
        rows = list(rows.select_related("stage__league").order_by("pk"))
        todo = []
        for match in rows:
            if action == UNPUBLISH:
                if match.is_published:
                    todo.append(match)
                continue
            if action == REPUBLISH and not match.is_published:
                continue
            if action == PUBLISH and match.is_published:
                continue
            if reason := _skip_reason(match):
                result.skipped.append(f"{_label(match)}: {reason}")
            else:
                todo.append(match)
        if todo:
            publishing = action != UNPUBLISH
            fields = {
                "visibility": Visibility.PUBLISHED if publishing else Visibility.INTERNAL,
                "published_at": now if publishing else None,
                # Answering the host's question by hand settles it.
                "publish_prompt_pending": False,
            }
            _update(todo, fields, actor)
            result.changed = len(todo)
            if publishing:
                _after_publish(tournament)
    return result


def _after_publish(tournament) -> None:
    """The host published something: the contacts get their one welcome mail (idempotent)."""
    from core.notifications.optin import after_publish

    after_publish(tournament)


def set_hide_placeholders(tournament, match_ids, hide: bool, *, actor=None) -> int:
    """Per-match "hide placeholders": an unresolved slot reads "Opponent to be decided"."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        rows = list(
            Match.objects.select_for_update(of=("self",))
            .filter(pk__in=list(match_ids), stage__league__tournament=tournament)
            .exclude(hide_placeholders=hide)
            .order_by("pk")
        )
        if not rows:
            return 0
        _update(rows, {"hide_placeholders": hide}, actor)
        return len(rows)


# --- Adding a match to a published round -------------------------------------------------


def flag_added_matches(stage, new_matches) -> list[Match]:
    """Mark new matches that join a round whose other matches are all published.

    Called by the fixture writers (``write_matches``) after creating rows: "everything else in
    this round is published". The matches stay internal until the host answers; the pages show
    the prompt (``pending_prompts``). Returns the flagged matches.
    """
    new_pks = {m.pk for m in new_matches if not m.is_bye}
    if not new_pks:
        return []
    flagged = []
    for _title, matches in rounds_of(stage):
        others = [m for m in matches if m.pk not in new_pks and m.status != "cancelled"]
        mine = [m for m in matches if m.pk in new_pks and not m.is_published]
        if mine and others and all(m.is_published for m in others):
            flagged.extend(mine)
    _update(flagged, {"publish_prompt_pending": True})
    return flagged


def pending_prompts(stage) -> list[Match]:
    """The matches waiting for the host's "Publish this one too?" answer."""
    return list(
        Match.objects.filter(
            stage=stage, publish_prompt_pending=True, visibility=Visibility.INTERNAL
        )
        .select_related("home_team", "away_team")
        .order_by("sequence", "id")
    )


def answer_prompt(tournament, stage, publish: bool, *, actor=None) -> PublishResult:
    """Yes publishes the waiting matches; no keeps them internal. Either way it is settled."""
    ids = [m.pk for m in pending_prompts(stage)]
    result = PublishResult(action=PUBLISH)
    if ids and publish:
        result = set_visibility(tournament, ids, PUBLISH, actor=actor, stage=stage)
    with transaction.atomic():
        lock_tournament(tournament.pk)
        waiting = Match.objects.filter(pk__in=ids, stage=stage, publish_prompt_pending=True)
        _update(list(waiting), {"publish_prompt_pending": False}, actor)
    return result


def publish_quietly(matches) -> int:
    """Publish a queryset of matches without the welcome mail: for seeding the demo and the
    CatiGoal replay, where the schedule is already public elsewhere. Still audited."""
    rows = list(matches.filter(visibility=Visibility.INTERNAL))
    _update(rows, {"visibility": Visibility.PUBLISHED, "published_at": timezone.now()})
    return len(rows)


def unpublished_count(stage) -> int:
    """Matches of ``stage`` a host could still publish: internal, not a bye, not cancelled."""
    return (
        Match.objects.internal()
        .filter(stage=stage, is_bye=False)
        .exclude(status=Match.Status.CANCELLED)
        .count()
    )
