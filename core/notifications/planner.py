"""Plan reminders and change notices.

``plan_tournament(tournament, now)`` reads every schedule item the opted-in people of one
tournament care about, compares it with what each of them was last told
(``NotifiedItemState``), and queues notification ``OutboundEmail`` rows.

Rules, in the order they run for one recipient:

1. **Baseline.** A recipient seen for the first time is baselined silently: their current
   schedule is not reported as "changes".
2. **Diff.** Each live item is compared with the last thing the person knew. A difference
   sets ``pending_since``; a difference that goes away again (a change and its revert)
   clears it, so nothing is sent. Items that have started or finished produce nothing.
3. **Reminders** go out at ``start - lead`` (until the start), once per start time, ignoring
   caps. A pending change to the same item is merged into the reminder.
4. **Change notices** are batched: due once the oldest pending change is ``batch_minutes``
   old, or at once when an item is about to start (urgent). A recipient at ``NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR`` keeps their
   changes pending for the next window. One message lists every pending item's final state.

Nothing is planned for archived tournaments, switched-off tournaments, draft stages (the
providers skip them) or outside the tournament dates. The planner writes only unaudited
tables. ``plan_recipient`` is pure (no writes) so the "Why wasn't I notified?" lookup can
run the very same code.

The rules run once per channel: e-mail to the opted-in addresses, push to the people whose app
takes it (``core.notifications.push``). Each channel keeps its own state rows, so one never
decides what the other was told.
"""

import copy
import datetime
import hashlib
import logging
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.archive import TournamentArchived, lock_tournament
from core.models import (
    NotificationRecipientState,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
    Team,
    Tournament,
    tournament_tz,
)
from core.notifications import optin as optins
from core.notifications import reminders
from core.notifications.archive_prompt import plan_archive_prompts, preview_archive_prompts
from core.notifications.audience import Audience, FollowerPrefs, audience, push_audience
from core.notifications.items import Item, all_items
from core.notifications.models import CHANNEL_EMAIL, CHANNEL_PUSH
from core.notifications.passes import register_planner
from core.notifications.push import queue as push_queue

logger = logging.getLogger(__name__)

Kind = OutboundEmail.Kind
CAP_WINDOW = datetime.timedelta(hours=1)


# --- time helpers ---------------------------------------------------------------------


def fmt_when(value, tz: ZoneInfo) -> str:
    """ "Sat 14 Mar 14:20 CET" in the tournament's zone; ``value`` is a datetime or ISO string."""
    if isinstance(value, str):
        value = parse_datetime(value)
    if value is None:
        return "no time yet"
    return value.astimezone(tz).strftime("%a %-d %b %H:%M %Z")


DEFAULT_SHORT_NOTICE_MINUTES = 60


def short_notice_minutes(conf) -> int:
    """The tournament's short-notice warning time (Scheduling settings), the one number the
    batching skip, the warnings and the Outgoing mails "urgent" pill share."""
    from django.core.exceptions import ObjectDoesNotExist

    try:
        return conf.tournament.schedule_template.short_notice_minutes
    except ObjectDoesNotExist:
        return DEFAULT_SHORT_NOTICE_MINUTES


def _starts_within_urgent(start, now, conf) -> bool:
    return start is not None and start - now <= datetime.timedelta(
        minutes=short_notice_minutes(conf)
    )


def is_urgent(item, now, conf) -> bool:
    """A published change to ``item`` is urgent when the item starts within the tournament's
    short-notice warning time: its notice is not held for the batching window."""
    return _starts_within_urgent(item.start, now, conf)


def reminder_points(item, rules) -> list[tuple[str, datetime.datetime]]:
    """``[(key, when)]``: every reminder of one item, from the rules of ``core.notifications.reminders``.

    An event's own reminders are an item rule (``event:<pk>``) like any other.
    """
    return reminders.points(reminders.resolve(rules, item.target), item.start)


# --- the plan of one recipient -----------------------------------------------------------


@dataclass
class Upcoming:
    """A reminder that has not fired yet: what the dry run lists for the Outgoing mails page."""

    item_key: str
    item_kind: str  # the item's category
    title: str
    when: datetime.datetime  # when the reminder goes out
    start: datetime.datetime  # when the item starts
    point: str  # ``m15`` or ``a<epoch>``: which reminder of the item
    league_id: int | None = None
    team_id: int | None = None


@dataclass
class RecipientPlan:
    email: str
    baseline: bool = False
    deliveries: list[OutboundEmail] = field(default_factory=list)
    team_ids: dict[str, set[int]] = field(default_factory=dict)  # dedupe_key -> team ids
    save: list[NotifiedItemState] = field(default_factory=list)  # new or changed rows
    delete: list[NotifiedItemState] = field(default_factory=list)
    # Dry runs retain changes before reminder and notice simulation consumes them.
    pending_changes: list[NotifiedItemState] = field(default_factory=list)
    #: What the lookup shows: item key -> short status text.
    notes: dict[str, str] = field(default_factory=dict)
    held: str = ""  # why pending changes were not sent yet, for the lookup
    #: When held change notices are released (end of the batching window); ``None`` when not
    #: held, or held for another reason.
    held_until: datetime.datetime | None = None
    #: Every future reminder point of this recipient. Filled only on a dry run.
    upcoming: list[Upcoming] = field(default_factory=list)
    #: The teams this recipient is a contact of and whether they are a referee: what the
    #: Outgoing mails filters (team, league) match a row that is not stored yet against.
    audience_team_ids: set[int] = field(default_factory=set)
    #: Ordinary contact sports, excluding teams followed only as a visitor.
    recipient_sports: set[str] = field(default_factory=set)
    for_referee: bool = False


@dataclass
class TournamentContext:
    tournament: Tournament
    conf: NotificationSettings
    tz: ZoneInfo
    items: dict[tuple[str, int], list[Item]]
    changes_last_hour: dict[str, int]
    with_upcoming: bool = False
    rules: list = field(default_factory=list)  # the tournament's ReminderRules, loaded once
    channel: str = CHANNEL_EMAIL


def _recipient_items(ctx: TournamentContext, aud: Audience) -> dict[str, Item]:
    found: dict[str, Item] = {}
    for team_id in aud.all_team_ids:
        # A follower who is not also a contact of the team only gets its public items.
        contact = team_id in aud.team_ids
        for item in ctx.items.get(("team", team_id), []):
            if contact or item.public:
                found[item.key] = item
    for referee_id in aud.referee_ids:
        for item in ctx.items.get(("referee", referee_id), []):
            found[item.key] = item
    for scope in aud.extra_scopes:
        for item in ctx.items.get(scope, []):
            found[item.key] = item
    return found


NONE_YET = "none yet"
CHANGED_SINCE = "Changed since your last notice"


def _describe_change(state: NotifiedItemState, tz: ZoneInfo) -> tuple[str, dict | None]:
    """``(line, change)`` for one pending item. ``line`` is the plain text. ``change`` is set
    when values changed: ``{"item": "Opening ceremony, Fri 9 Apr 09:00", "rows": [{"label",
    "old", "new"}]}``, which the HTML e-mail shows with the old value struck through and the
    new one in bold. A new, cancelled or removed item is one sentence and has no ``change``."""
    old, new, title = state.notified_fp, state.current_fp, state.title
    if new is None:
        return f"No longer on your schedule: {title} (was {fmt_when(old.get('start'), tz)}).", None
    when = fmt_when(new.get("start"), tz)
    place = f", {new['field']}" if new.get("field") else ""
    word = "Location" if state.item_key.startswith("event:") else "Field"
    if old is None:
        return f"New: {title}, {when}{place}.", None
    if new.get("status") == "cancelled" and old.get("status") != "cancelled":
        return f"Cancelled: {title} ({fmt_when(old.get('start'), tz)}).", None
    rows = []

    def row(label, before, after):
        rows.append({"label": label, "old": before or NONE_YET, "new": after or NONE_YET})

    if new.get("start") != old.get("start"):
        row("Time", fmt_when(old.get("start"), tz), when)
    if "end" in old and new.get("end") != old.get("end") and new.get("end"):
        row("Ends", old.get("end") and fmt_when(old["end"], tz), fmt_when(new["end"], tz))
    if new.get("field") != old.get("field"):
        row(word, old.get("field"), new.get("field"))
    if "opponent" in new and new.get("opponent") != old.get("opponent"):
        from core.notifications.items import display_opponent

        before = old.get("opponent")
        row(
            "Opponent",
            before and display_opponent(before, bool(old.get("opponent_known"))),
            display_opponent(new["opponent"], bool(new.get("opponent_known"))),
        )
    if new.get("role") != old.get("role"):
        row("Your role", old.get("role"), new.get("role"))
    if new.get("round") != old.get("round"):
        row("Round", old.get("round"), new.get("round"))
    item = f"{title}, {when}"
    if not rows:
        return f"{item}: details changed.", None
    lines = [item] + [f"{r['label']}: {r['old']} → {r['new']}" for r in rows]
    return "\n".join(lines), {"item": item, "rows": rows}


def _link_path(ctx: TournamentContext, aud: Audience, teams_by_id: dict[int, Team]) -> str:
    slug = ctx.tournament.slug
    if aud.all_team_ids:
        team = teams_by_id.get(min(aud.all_team_ids))
        if team is not None:
            return reverse(
                "tournament:team_schedule",
                kwargs={"slug": slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
            )
    return reverse("tournament:my_matches", kwargs={"slug": slug})


TITLE_MAX = 200  # NotifiedItemState.title
KEY_MAX = 255  # OutboundEmail.dedupe_key


def fit_key(key: str) -> str:
    """A dedupe key that fits the column. Short keys stay as they are (so rows already queued
    keep deduplicating); a long one (long address, long item key) is cut and hashed."""
    if len(key) <= KEY_MAX:
        return key
    return f"{key[:200]}#{hashlib.sha256(key.encode()).hexdigest()[:40]}"


def plan_recipient(
    ctx: TournamentContext,
    aud: Audience,
    states: dict[str, NotifiedItemState],
    is_new: bool,
    now,
    teams_by_id: dict[int, Team],
) -> RecipientPlan:
    """Pure: reads ``states`` (mutating them in memory) and returns what to write."""
    conf, tz = ctx.conf, ctx.tz
    batch = datetime.timedelta(minutes=conf.batch_minutes)
    plan = RecipientPlan(
        email=aud.email,
        baseline=is_new,
        audience_team_ids=set(aud.all_team_ids),
        recipient_sports={
            teams_by_id[tid].league.league_type for tid in aud.team_ids if tid in teams_by_id
        },
        for_referee=bool(aud.referee_ids),
    )
    items = _recipient_items(ctx, aud)
    live = {
        key: item
        for key, item in items.items()
        if not item.finished and not (item.start and item.start <= now)
    }
    touched: dict[str, NotifiedItemState] = {}

    def state_for(item: Item) -> NotifiedItemState:
        st = states.get(item.key)
        if st is None:
            st = NotifiedItemState(
                tournament=ctx.tournament,
                email=aud.email,
                channel=ctx.channel,
                item_key=item.key,
            )
            states[item.key] = st
        touched[item.key] = st
        return st

    # 1-2. baseline or diff
    for key, item in live.items():
        existed = key in states
        st = state_for(item)
        fingerprint = {**item.fp, "_scope": list(item.scope)}
        # Existing Soccer fingerprints predate end times. Seed their baseline silently
        # on first observation so deployment does not announce every existing match.
        if (
            existed
            and key.startswith(("soccer.match:", "soccer.assign:"))
            and st.notified_fp is not None
            and "end" not in st.notified_fp
            and "end" in fingerprint
        ):
            st.notified_fp = {**st.notified_fp, "end": fingerprint["end"]}
        st.title, st.current_fp = item.title[:TITLE_MAX], fingerprint
        if is_new:
            st.notified_fp, st.pending_since = fingerprint, None
        elif not existed:
            st.notified_fp, st.pending_since = None, now
        elif st.notified_fp == fingerprint:
            st.pending_since = None
        else:
            st.pending_since = st.pending_since or now
    for key, st in list(states.items()):
        if key in live:
            continue
        started = st.notified_fp and st.notified_fp.get("start")
        started = parse_datetime(started) if started else None
        if key in items or st.notified_fp is None or (started and started <= now):
            plan.delete.append(st)  # finished, started, or never told and now gone
            del states[key]
        else:  # gone from the schedule: tell them once
            st.current_fp = None
            st.pending_since = st.pending_since or now
            touched[key] = st

    if ctx.with_upcoming:
        plan.pending_changes = [copy.copy(st) for st in states.values() if st.pending_since]

    want_reminders = conf.reminders_enabled and aud.optin.reminders
    want_changes = conf.changes_enabled and aud.optin.changes
    link = _link_path(ctx, aud, teams_by_id)
    team_ids = set(aud.all_team_ids)

    def make(
        kind,
        key,
        subject,
        lines,
        heading,
        expires=None,
        item=None,
        types=None,
        scopes=(),
        changes=None,
    ):
        key = fit_key(key)
        represented = [item.scope] if item is not None else scopes
        payload = {
            "heading": heading,
            "lines": lines,
            "link_path": link,
            "link_label": "Open your schedule",
            "manage_path": aud.manage_path,
            "recipient_sports": {sport: True for sport in plan.recipient_sports},
            "scopes": [list(scope) for scope in represented if scope],
            "why": "you follow a team"
            if isinstance(aud.optin, FollowerPrefs)
            else "an organizer added your address to the schedule emails",
        }
        line_scopes = [item.scope] * len(lines) if item is not None else scopes
        payload["parts"] = [
            {
                "type": Kind.CHANGE
                if kind == Kind.REMINDER and index and Kind.CHANGE in (types or [])
                else kind,
                "line": line,
                "scope": list(scope) if scope else None,
            }
            for index, (line, scope) in enumerate(zip(lines, line_scopes, strict=True))
        ]
        for part, change in zip(payload["parts"], changes or (), strict=False):
            if change:
                part["change"] = change
        if item is not None:
            payload["item_fp"] = item.fp
        content_teams = sorted({scope[1] for scope in represented if scope and scope[0] == "team"})
        if content_teams and (team := teams_by_id.get(content_teams[0])) is not None:
            payload["link_path"] = reverse(
                "tournament:team_schedule",
                kwargs={
                    "slug": ctx.tournament.slug,
                    "abbrev": team.league.abbrev,
                    "team_pk": team.pk,
                },
            )
        if isinstance(aud.optin, FollowerPrefs):
            stops = [
                {"team": teams_by_id[tid].name, "path": f"/notify/follow/{aud.follow_tokens[tid]}/"}
                for tid in content_teams
                if tid in aud.follow_tokens and tid in teams_by_id
            ]
            payload["follow_stops"] = stops
            payload["manage_path"] = stops[0]["path"] if stops else ""
        if expires:
            payload["expires_at"] = expires.isoformat()
        about = [teams_by_id[tid] for tid in sorted(team_ids) if tid in teams_by_id]
        sport, team_name = OutboundEmail.sport_and_name(about, for_referee=bool(aud.referee_ids))
        delivery = OutboundEmail(
            tournament=ctx.tournament,
            to_email=aud.email,
            kind=kind,
            types=list(types or [kind]),
            team=about[0] if len(about) == 1 else None,
            sport=sport,
            team_name=team_name,
            for_referee=bool(aud.referee_ids),
            subject=subject[:255],
            payload=payload,
            send_after=now,
            dedupe_key=key,
            item_kind=item.category if item else "",
            item_key=item.key if item else "",
        )
        plan.deliveries.append(delivery)
        plan.team_ids[key] = team_ids
        return delivery

    # 3. reminders
    for key, item in live.items():
        st = states[key]
        if item.start is None or item.cancelled:
            plan.notes[key] = "no reminder: " + ("cancelled" if item.cancelled else "no time yet")
            continue
        if not want_reminders:
            plan.notes[key] = "no reminder: reminders are off"
            continue
        points = reminder_points(item, ctx.rules)
        stamp = item.start.isoformat()
        sent = (
            set(st.reminded_points.get("sent", []))
            if st.reminded_points.get("start") == stamp
            else set()
        )
        due = [(k, at) for k, at in points if at <= now and k not in sent]
        later = [at for k, at in points if at > now and k not in sent]
        if due and is_new and ctx.channel == CHANNEL_PUSH:
            # The person just switched push on in the app and is looking at their schedule: a
            # reminder already past is not sent late, or one sign-in could ring once per item.
            st.reminded_points = {"start": stamp, "sent": sorted(sent | {k for k, _ in due})}
            due = []
        if ctx.with_upcoming:
            plan.upcoming += [
                Upcoming(
                    item.key,
                    item.category,
                    item.title,
                    at,
                    item.start,
                    k,
                    league_id=item.league_id,
                    team_id=item.team_id,
                )
                for k, at in points
                if at > now and k not in sent
            ]
        if not due:
            if later:
                plan.notes[key] = f"reminder due at {fmt_when(min(later), tz)}"
            else:
                plan.notes[key] = f"reminder already sent for {fmt_when(item.start, tz)}"
            continue
        # Reminders that fell due together (a late plan, a skipped pass) go out as one: the
        # closest to the start, so nobody gets "1 day before" an hour before.
        chosen_key = max(due, key=lambda point: point[1])[0]
        place = f", {item.fp['field']}" if item.fp.get("field") else ""
        if item.extra.get("kind_label"):
            # "Interview in 15 minutes, Room B": a non-game event reads by its kind.
            minutes = max(int((item.start - now).total_seconds() // 60), 0)
            lines = [f"{item.extra['kind_label']} in {minutes} minutes{place}."]
            subject = f"Reminder: {item.extra['kind_label']} in {minutes} minutes{place}"
        else:
            lines = [f"{item.title}, {fmt_when(item.start, tz)}{place}."]
            subject = f"Reminder: {item.title} at {fmt_when(item.start, tz)}"
        types = [Kind.REMINDER]
        change_from, changes = st.notified_fp, None
        if st.pending_since and want_changes:
            line, change = _describe_change(st, tz)
            lines.append(f"{CHANGED_SINCE}: {line}")
            changes = [None, change and {**change, "lead": CHANGED_SINCE}]
            st.notified_fp, st.pending_since = st.current_fp, None
            types.append(Kind.CHANGE)  # a reminder that also tells about a change is both
        suffix = f":{chosen_key}"
        delivery = make(
            Kind.REMINDER,
            f"rem:{ctx.tournament.pk}:{aud.email}:{key}:{item.start.isoformat()}{suffix}",
            subject,
            lines,
            f"Coming up at {fmt_when(item.start, tz)}",
            expires=item.start,
            item=item,
            types=types,
            changes=changes,
        )
        if Kind.CHANGE in types:
            delivery.payload["change_from"] = change_from
        sent |= {k for k, _ in due}
        st.reminded_points = {"start": stamp, "sent": sorted(sent)}
        st.reminded_for = item.start
        plan.notes[key] = f"reminder queued for {fmt_when(item.start, tz)}"

    # 4. change notices
    pending = [st for st in states.values() if st.pending_since]
    if pending and not want_changes:
        for st in pending:  # told nothing, but stay in step so a later opt-in is not flooded
            if st.current_fp is None:
                plan.delete.append(st)
                del states[st.item_key]
            else:
                st.notified_fp, st.pending_since = st.current_fp, None
        plan.held = "change notices are off for this person or tournament"
    elif pending:
        oldest = min(st.pending_since for st in pending)

        def start_of(st):
            fp = st.current_fp or st.notified_fp or {}
            return parse_datetime(fp["start"]) if fp.get("start") else None

        def urgent(st):
            start = start_of(st)
            if start is None:
                return False
            return _starts_within_urgent(start, now, conf)

        is_urgent = any(urgent(st) for st in pending)
        if not is_urgent and now < oldest + batch:
            plan.held = f"collecting changes until {fmt_when(oldest + batch, tz)}"
            plan.held_until = oldest + batch
        elif (
            ctx.changes_last_hour.get(aud.email, 0)
            >= settings.NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR
        ):
            plan.held = "change notices per hour reached: held for the next window"
        else:
            ordered_pending = sorted(pending, key=lambda s: s.item_key)
            lines, scopes, changes = [], [], []
            for st in ordered_pending:
                line, change = _describe_change(st, tz)
                lines.append(line)
                changes.append(change)
                scope = (st.current_fp or st.notified_fp or {}).get("_scope")
                if scope is None and st.item_key in items:
                    scope = items[st.item_key].scope
                scopes.append(scope)
            make(
                Kind.CHANGE,
                f"chg:{ctx.tournament.pk}:{aud.email}:{int(oldest.timestamp())}",
                "Schedule change" + ("s" if len(lines) > 1 else "") + f" for {ctx.tournament.name}",
                lines,
                "Your schedule changed",
                scopes=scopes,
                changes=changes,
            )
            for st in pending:
                if st.current_fp is None:
                    plan.delete.append(st)
                    states.pop(st.item_key, None)
                else:
                    st.notified_fp, st.pending_since = st.current_fp, None
    plan.save = [st for key, st in touched.items() if key in states]
    return plan


# --- one tournament ------------------------------------------------------------------------


def _changes_last_hour(tournament, now) -> list[str]:
    """The address of each change notice of the last hour, sent or waiting."""
    return list(
        OutboundEmail.objects.filter(
            tournament=tournament,
            kind=Kind.CHANGE,
        )
        .filter(
            Q(sent_at__gt=now - CAP_WINDOW)
            | Q(status__in=["queued", "sending"], created_at__gt=now - CAP_WINDOW)
        )
        .values_list("to_email", flat=True)
    )


def _context(
    tournament, conf, now, with_upcoming=False, channel=CHANNEL_EMAIL
) -> TournamentContext:
    items: dict[tuple[str, int], list[Item]] = {}
    for item in all_items(tournament):
        items.setdefault(item.scope, []).append(item)
    recent = (
        push_queue.changes_since(tournament, now - CAP_WINDOW)
        if channel == CHANNEL_PUSH
        else _changes_last_hour(tournament, now)
    )
    counts: dict[str, int] = {}
    for email in recent:
        counts[email] = counts.get(email, 0) + 1
    return TournamentContext(
        tournament,
        conf,
        tournament_tz(tournament),
        items,
        counts,
        with_upcoming,
        reminders.load_rules(tournament, include_seed=conf._state.adding),
        channel,
    )


def plan_tournament(
    tournament, now=None, *, only_email=None, dry_run=False, conf=None, channel=CHANNEL_EMAIL
) -> list[RecipientPlan]:
    """Plan (and, unless ``dry_run``, write) one tournament. Safe to race: it locks the
    settings row (``skip_locked``) and the tournament row, and deliveries are unique by
    ``dedupe_key``. A dry run may be given the settings to plan under (``conf``, unsaved)."""
    now = now or timezone.now()
    if dry_run:
        if tournament.is_archived:
            return []
        return _run(tournament, now, only_email, write=False, conf=conf, channel=channel)
    try:
        with transaction.atomic():
            conf = (
                NotificationSettings.objects.select_for_update(skip_locked=True)
                .filter(tournament=tournament, enabled=True)
                .first()
            )
            if conf is None:
                return []
            lock_tournament(tournament.pk)
            return _run(tournament, now, only_email, write=True, conf=conf, channel=channel)
    except TournamentArchived:
        return []


def _run(
    tournament, now, only_email, *, write, conf=None, channel=CHANNEL_EMAIL
) -> list[RecipientPlan]:
    conf = conf or NotificationSettings.objects.filter(tournament=tournament).first()
    if conf is None:
        return []
    reach = (
        push_audience(tournament) if channel == CHANNEL_PUSH else audience(tournament, conf=conf)
    )
    if only_email is not None:
        reach = {e: a for e, a in reach.items() if e == only_email.strip().lower()}
    if not reach:
        return []
    ctx = _context(tournament, conf, now, with_upcoming=not write, channel=channel)
    all_states: dict[str, dict[str, NotifiedItemState]] = {}
    for st in NotifiedItemState.objects.filter(tournament=tournament, channel=channel):
        all_states.setdefault(st.email, {})[st.item_key] = st
    known = set(
        NotificationRecipientState.objects.filter(
            tournament=tournament, channel=channel
        ).values_list("email", flat=True)
    )
    team_ids = {tid for a in reach.values() for tid in a.all_team_ids}
    teams_by_id = {t.pk: t for t in Team.objects.filter(pk__in=team_ids).select_related("league")}
    plans = [
        plan_recipient(
            ctx, aud, all_states.setdefault(email, {}), email not in known, now, teams_by_id
        )
        for email, aud in sorted(reach.items())
    ]
    if write:
        _write(tournament, plans, known, now, channel)
    return plans


def _fresh_deliveries(wanted):
    taken = set(
        OutboundEmail.objects.filter(dedupe_key__in=[d.dedupe_key for d in wanted]).values_list(
            "dedupe_key", flat=True
        )
    )
    return [d for d in wanted if d.dedupe_key not in taken]


def _write(tournament, plans, known, now, channel) -> None:
    NotificationRecipientState.objects.bulk_create(
        [
            NotificationRecipientState(
                tournament=tournament, email=p.email, channel=channel, baselined_at=now
            )
            for p in plans
            if p.email not in known
        ],
        ignore_conflicts=True,
    )
    new = [s for p in plans for s in p.save if s.pk is None]
    old = [s for p in plans for s in p.save if s.pk is not None]
    now_ = timezone.now()
    for s in old:
        s.updated_at = now_
    NotifiedItemState.objects.bulk_create(new, ignore_conflicts=True)
    NotifiedItemState.objects.bulk_update(
        old,
        [
            "notified_fp",
            "current_fp",
            "title",
            "pending_since",
            "reminded_for",
            "reminded_points",
            "updated_at",
        ],
    )
    gone = [s.pk for p in plans for s in p.delete if s.pk is not None]
    if gone:
        NotifiedItemState.objects.filter(pk__in=gone).delete()
    wanted = [d for p in plans for d in p.deliveries]
    if not wanted:
        return
    if channel == CHANNEL_PUSH:
        push_queue.enqueue(tournament, wanted)
        return
    fresh = _fresh_deliveries(wanted)
    try:
        with transaction.atomic():
            created = OutboundEmail.objects.bulk_create(fresh)
    except IntegrityError:  # a racing planner won; one at a time then
        created = []
        for d in fresh:
            try:
                with transaction.atomic():
                    d.save()
                created.append(d)
            except IntegrityError:
                continue
    through = OutboundEmail.teams.through
    links = [
        through(outboundemail_id=d.pk, team_id=tid)
        for plan in plans
        for d in created
        if d.dedupe_key in plan.team_ids
        for tid in plan.team_ids[d.dedupe_key]
    ]
    through.objects.bulk_create(links, ignore_conflicts=True)


# --- all tournaments -------------------------------------------------------------------------


class PlanningFailed(Exception):
    """Raised after every tournament was tried, so the heartbeat records the failure."""


def _pass_tournaments(now):
    candidates = Tournament.objects.filter(
        is_archived=False, notification_settings__enabled=True
    ).select_related("notification_settings")
    for tournament in candidates:
        today = now.astimezone(tournament_tz(tournament)).date()
        slack = datetime.timedelta(days=1)
        if not (tournament.start_date - slack <= today <= tournament.end_date + slack):
            continue
        yield tournament


def preview_all(now) -> tuple[list[OutboundEmail], str]:
    """Due notifications the built-in planner would queue, without changing any state."""
    wanted, failed = [], []
    for tournament in _pass_tournaments(now):
        try:
            wanted.extend(
                d for p in plan_tournament(tournament, now, dry_run=True) for d in p.deliveries
            )
        except Exception:
            logger.exception("Previewing notifications for %s failed", tournament.slug)
            failed.append(tournament.slug)
    return _fresh_deliveries(wanted), (
        "planning failed for: " + ", ".join(failed) if failed else ""
    )


def plan_all(now=None) -> int:
    """The pass's planner: every enabled, unarchived tournament within its dates (one day of
    slack either side). Returns the number of deliveries queued."""
    now = now or timezone.now()
    queued = 0
    failed: list[str] = []
    for tournament in _pass_tournaments(now):
        try:
            optins.enroll_unactivated_referees(tournament)  # no-op unless the setting is on
            queued += sum(len(p.deliveries) for p in plan_tournament(tournament, now))
        except Exception:
            # One broken tournament must not stop the others: go on, report at the end.
            logger.exception("Planning notifications for %s failed", tournament.slug)
            failed.append(tournament.slug)
    if failed:
        raise PlanningFailed("planning failed for: " + ", ".join(failed))
    return queued


def plan_push(now=None) -> int:
    """``plan_all`` for the push channel. Returns the number of notices planned."""
    now = now or timezone.now()
    planned = 0
    failed: list[str] = []
    if not push_queue.anyone_takes_push():
        return 0
    for tournament in _pass_tournaments(now):
        try:
            planned += sum(
                len(p.deliveries) for p in plan_tournament(tournament, now, channel=CHANNEL_PUSH)
            )
        except Exception:
            logger.exception("Planning push notifications for %s failed", tournament.slug)
            failed.append(tournament.slug)
    if failed:
        raise PlanningFailed("planning push failed for: " + ", ".join(failed))
    return planned


def preview_push(now) -> tuple[list, str]:
    """The dry run forecasts mail; push is no mail."""
    return [], ""


register_planner(plan_all, preview=preview_all)
register_planner(plan_push, preview=preview_push)
register_planner(plan_archive_prompts, preview=preview_archive_prompts)
