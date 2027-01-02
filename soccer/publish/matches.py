"""Publishing Soccer matches (2026-11-03): one visibility per match, bulk actions over rounds.

Two levels only, internal and published (``core.visibility``). A round or stage is not a
stored state: publishing one is a bulk action over its matches, like unpublishing. The host UI
is a table of the stage's matches (``soccer.views.publish``) with checkboxes.

Rules, all in this module:

* Byes and cancelled matches are never published first (nothing to tell anyone). A published
  match that is cancelled later is the exception: its cancellation is published like any change.
* A match without a start time may be published: teams see it under "to be scheduled", a
  planned round reads "not yet scheduled" (the host decides, nothing is refused).
* A match that starts before the one that decides its teams has ended is published only with the
  committee's clearance (``soccer.schedule.clearance``), judged on what the public would see.
* One ``UPDATE`` per action under the tournament lock; ``Match.version`` is not bumped
  (visibility is not result data, a bump would make live scoring see false conflicts). One
  audit entry per match is written with ``log_bulk``.
* Publishing stores the published snapshot (``soccer.publish.snapshot``): what teams, the public, the
  feeds and the notifications read. Saving a published match changes the working values only;
  "Publish changes" (``publish_changes``, per stage, round or tournament) copies them over. The
  planner compares each person's last known state with the snapshot, so change notices go out
  when a snapshot changes, never on a plain save.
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

from core.activity.audit import log_bulk
from core.archive import lock_tournament
from core.visibility import Visibility
from soccer.models import Match
from soccer.publish.snapshot import CHANGED, PUBLISHED, snapshot_of
from soccer.schedule import clearance
from soccer.services import live_teams
from soccer.stages.sections import sections

PUBLISH = "publish"
UNPUBLISH = "unpublish"
REPUBLISH = "republish"
ACTIONS = (PUBLISH, UNPUBLISH, REPUBLISH)


@dataclass
class PublishResult:
    action: str
    changed: int = 0
    # Matches with changed published content, for applying notice choices.
    changed_ids: list[int] = field(default_factory=list)
    #: Selected matches that were skipped, ``"SF1: no start time yet"``.
    skipped: list[str] = field(default_factory=list)


def _update(rows, fields: dict, actor=None) -> None:
    """Write ``fields`` to ``rows`` and log one audit entry per row (``update()`` skips the
    signals). A value may be a callable taking the match (the snapshot differs per row)."""
    rows = list(rows)
    if not rows:
        return
    before = {m.pk: {name: getattr(m, name) for name in fields} for m in rows}
    after = {m.pk: {n: v(m) if callable(v) else v for n, v in fields.items()} for m in rows}
    if any(callable(v) for v in fields.values()):
        for m in rows:
            for name, value in after[m.pk].items():
                setattr(m, name, value)
        Match.objects.bulk_update(rows, list(fields))
    else:
        Match.objects.filter(pk__in=[m.pk for m in rows]).update(**fields)
    log_bulk(
        rows,
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes_for=lambda m: {
            name: [str(before[m.pk][name]), str(value)]
            for name, value in after[m.pk].items()
            if before[m.pk][name] != value
        },
    )


def rounds_of(stage) -> list[tuple[str, list[Match]]]:
    """``(title, matches)`` for each round (Swiss), group (round robin) or knockout round of
    the stage's non-bye matches. The same grouping as the stage progress board."""
    matches = list(
        Match.objects.filter(stage=stage, is_bye=False)
        .select_related("stage_round", "home_team", "away_team", "field")
        .prefetch_related("match_referees")
        .order_by("sequence", "id")
    )
    return sections(stage, matches)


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
        rows = list(
            rows.select_related("stage__league").prefetch_related("match_referees").order_by("pk")
        )
        todo = []
        for match in rows:
            if action == UNPUBLISH:
                if match.is_published:
                    todo.append(match)
                continue
            if action == REPUBLISH and not match.is_published:
                continue
            if action == PUBLISH and match.is_published:
                # Publishing a published match publishes its changes (nothing if it has none).
                if match.publish_state == CHANGED or match.published_snapshot is None:
                    todo.append(match)
                continue
            # A published match that was cancelled meanwhile can still be republished.
            if (reason := _skip_reason(match)) and not (match.is_published and not match.is_bye):
                result.skipped.append(f"{_label(match)}: {reason}")
            else:
                todo.append(match)
        if todo and action != UNPUBLISH:
            todo = _hold_early(tournament, todo, result)
        if todo:
            publishing = action != UNPUBLISH
            if publishing:
                _seed_legacy_notice_ends(tournament, todo)
            fields = {
                "visibility": Visibility.PUBLISHED if publishing else Visibility.INTERNAL,
                "published_at": now if publishing else None,
                "published_snapshot": snapshot_of if publishing else None,
                # Answering the host's question by hand settles it.
                "publish_prompt_pending": False,
            }
            result.changed_ids = [
                match.pk
                for match in todo
                if action != REPUBLISH
                or match.publish_state == CHANGED
                or match.published_snapshot is None
            ]
            _update(todo, fields, actor)
            live_teams.published(todo, host=actor)
            result.changed = len(todo)
            if publishing:
                _after_publish(tournament)
    return result


def _hold_early(tournament, matches, result: PublishResult) -> list[Match]:
    """``matches`` without those that may not be published for an early start
    (``clearance.uncleared``), each of these named in ``result.skipped``."""
    # Publishing one without changes again changes nothing for the public.
    early = clearance.uncleared(tournament, [m for m in matches if m.publish_state != PUBLISHED])
    for match in matches:
        if match.pk not in early:
            continue
        waiting, feeder, together = early[match.pk]
        # The other match of the pair was selected too, and did not go out either.
        other = feeder if waiting.pk == match.pk else waiting
        other_held = other.pk in early and (together or other is waiting)
        waiting, feeder = _label(waiting), _label(feeder)
        if other_held:
            what = "the change to " if other.is_published else ""
            reason = (
                f"{what}{_label(other)} was skipped too, so the public would see {waiting} start "
                f"before {feeder} has ended"
            )
        elif together:
            reason = (
                f"if it is published alone, the public sees {waiting} start before {feeder} has "
                f"ended. Publish {waiting} and {feeder} together"
            )
        else:
            reason = (
                f"{waiting} starts before {feeder} has ended, and nobody cleared that in the to-dos"
            )
        result.skipped.append(f"{_label(match)}: {reason}")
    return [m for m in matches if m.pk not in early]


def _seed_legacy_notice_ends(tournament, matches) -> None:
    """Preserve recoverable pre-upgrade recipient baselines before replacing snapshots."""
    import datetime as dt

    from django.db.models import Q
    from django.utils.dateparse import parse_datetime

    from core.notifications.models import NotifiedItemState

    durations = {}
    for match in matches:
        snap = match.published_snapshot
        if not match.is_published or snap is None:
            continue
        seconds = snap.get("effective_duration", snap.get("duration"))
        if seconds is not None:
            durations[match.pk] = dt.timedelta(seconds=seconds)
    if not durations:
        return
    changed = []
    ids = list(durations)
    # Keep each portable OR query comfortably below SQLite's expression-depth limit.
    for offset in range(0, len(ids), 200):
        scope = Q()
        for pk in ids[offset : offset + 200]:
            scope |= Q(item_key__startswith=f"soccer.match:{pk}:") | Q(
                item_key__startswith=f"soccer.assign:{pk}:"
            )
        states = (
            NotifiedItemState.objects.select_for_update()
            .filter(scope, tournament=tournament, notified_fp__isnull=False)
            .exclude(notified_fp__has_key="end")
        )
        for state in states:
            parts = state.item_key.split(":", 2)
            if len(parts) != 3 or not parts[1].isdigit() or int(parts[1]) not in durations:
                continue
            if state.notified_fp is None or "end" in state.notified_fp:
                continue
            duration = durations[int(parts[1])]
            for name in ("notified_fp", "current_fp"):
                fingerprint = getattr(state, name)
                if fingerprint is None or "end" in fingerprint:
                    continue
                start = parse_datetime(fingerprint.get("start") or "")
                setattr(
                    state,
                    name,
                    {**fingerprint, "end": (start + duration).isoformat() if start else None},
                )
            changed.append(state)
    if changed:
        NotifiedItemState.objects.bulk_update(changed, ["notified_fp", "current_fp"])


def changed_matches(tournament, *, stage=None, match_ids=None) -> list[Match]:
    """Published matches whose working values differ from the published snapshot."""
    rows = Match.objects.published().filter(stage__league__tournament=tournament)
    if stage is not None:
        rows = rows.filter(stage=stage)
    if match_ids is not None:
        rows = rows.filter(pk__in=list(match_ids))
    return [
        m
        for m in rows.select_related("stage__league")
        .prefetch_related("match_referees")
        .order_by("pk")
        if m.publish_state == CHANGED
    ]


def changed_count(tournament, *, stage=None) -> int:
    return len(changed_matches(tournament, stage=stage))


def publish_changes(tournament, *, stage=None, match_ids=None, actor=None) -> PublishResult:
    """Copy the working values of every published match with unpublished changes into its
    snapshot: the one moment its teams and followers hear about it. ``stage`` or ``match_ids``
    (a round) narrow it; neither means the whole tournament. Matches without changes are left
    alone (no new snapshot, no notice)."""
    ids = [m.pk for m in changed_matches(tournament, stage=stage, match_ids=match_ids)]
    return set_visibility(tournament, ids, PUBLISH, actor=actor, stage=stage)


def _after_publish(tournament) -> None:
    """The host published something: the contacts get their one welcome mail (idempotent)."""
    from core.notifications.optin import after_publish

    after_publish(tournament)


def set_hide_placeholders(tournament, match_ids, hide: bool, *, actor=None, stage=None) -> int:
    """Per-match "hide placeholders": an unresolved slot reads "Opponent to be decided"."""
    with transaction.atomic():
        lock_tournament(tournament.pk)
        rows = Match.objects.select_for_update(of=("self",)).filter(
            pk__in=list(match_ids), stage__league__tournament=tournament
        )
        if stage is not None:
            rows = rows.filter(stage=stage)
        rows = list(rows.exclude(hide_placeholders=hide).order_by("pk"))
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
    """Yes publishes the waiting matches, and one held for a clearance keeps waiting. No keeps
    them all internal and settles them."""
    ids = [m.pk for m in pending_prompts(stage)]
    result = PublishResult(action=PUBLISH)
    with transaction.atomic():
        lock_tournament(tournament.pk)
        if publish:
            result = set_visibility(tournament, ids, PUBLISH, actor=actor, stage=stage)
            # A bye or a cancelled match is never published, so nothing is left to ask about it.
            ids = [m.pk for m in pending_prompts(stage) if m.pk in ids and _skip_reason(m)]
        waiting = Match.objects.filter(pk__in=ids, stage=stage, publish_prompt_pending=True)
        _update(list(waiting), {"publish_prompt_pending": False}, actor)
    return result


def publish_quietly(matches) -> int:
    """Publish a queryset of matches without the welcome mail: for seeding the demo and the
    CatiGoal replay, where the schedule is already public elsewhere. Still audited."""
    rows = list(matches.filter(visibility=Visibility.INTERNAL).prefetch_related("match_referees"))
    _update(
        rows,
        {
            "visibility": Visibility.PUBLISHED,
            "published_at": timezone.now(),
            "published_snapshot": snapshot_of,
        },
    )
    return len(rows)


# --- The reminder after a cancel (P-4, V8-11) -----------------------------------------------

REMINDER_SESSION_KEY = "publish_reminder"


def remind_to_publish_cancels(request, stage, *, can_publish: bool) -> int:
    """Queue the in-page "publish this change" dialog for the cancelled matches of ``stage``
    whose cancellation is not published yet. Every cancel path calls it after the save (the
    result form, the automatic Swiss pairing); the dialog shows on the next page that renders
    the base template, once (``pop_publish_reminder``). Returns how many matches it names."""
    codes = [
        m.code
        for m in Match.objects.published().filter(stage=stage, status=Match.Status.CANCELLED)
        if "cancelled" in (m.published_snapshot or {}) and not m.published_snapshot["cancelled"]
    ]
    if not codes:
        return 0
    from django.urls import reverse

    league = stage.league
    entry = {
        "codes": codes,
        "url": reverse(
            "soccer:stage_publish",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        if can_publish
        else "",
    }
    queued = [e for e in request.session.get(REMINDER_SESSION_KEY, []) if e["url"] != entry["url"]]
    request.session[REMINDER_SESSION_KEY] = [*queued, entry]
    return len(codes)


def pop_publish_reminder(request) -> list[dict]:
    """The queued reminders, once: ``[{"codes": [...], "url": "..."}]`` (empty without a
    session or when nothing is queued)."""
    session = getattr(request, "session", None)
    if session is None or REMINDER_SESSION_KEY not in session:
        return []
    return session.pop(REMINDER_SESSION_KEY)


def unpublished_count(stage) -> int:
    """Matches of ``stage`` a host could still publish: internal, not a bye, not cancelled."""
    return (
        Match.objects.internal()
        .filter(stage=stage, is_bye=False)
        .exclude(status=Match.Status.CANCELLED)
        .count()
    )
