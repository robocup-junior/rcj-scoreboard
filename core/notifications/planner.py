"""Plan reminders and change notices.

``plan_tournament(tournament, now)`` reads every schedule item the opted-in people of one
tournament care about, compares it with what each of them was last told
(``NotifiedItemState``), and queues notification ``OutboundEmail`` rows.

Rules, in the order they run for one recipient:

1. **Baseline.** A recipient seen for the first time is baselined silently: their current
   schedule is not reported as "changes".
2. **Diff.** Each live item is compared with the last thing the person knew. A difference
   sets ``pending_since``; a difference that goes away again (a change and its revert)
   clears it, so nothing is sent. Items that have started or finished produce nothing; what
   the person knew of a started item is kept until it is over, in case it is delayed.
3. **Reminders** go out at ``start - lead`` (until the start), once per start time, ignoring
   caps. A pending change to the same item is merged into the reminder, unless that reminder
   already went out (the item moved away and back): then it stays pending for step 4.
4. **Change notices** are batched: due once the oldest pending change is ``batch_minutes``
   old, or at once when an item is about to start (urgent). A recipient at
   ``NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR`` keeps their changes pending for the next window.
   One message lists every pending item's final state.

Steps 1, 2 and 4 start one day before the tournament. An earlier pass (``reminders_only``)
queues only the reminders that are due, so nobody is told about a schedule still being made.

Nothing is planned for archived tournaments, switched-off tournaments, draft stages (the
providers skip them) or outside the window of ``_plan_in_window``. The planner writes only unaudited
tables. ``_RecipientPlanner`` writes nothing, so the "Why wasn't I notified?" lookup runs the
very same code (``dry_run``).
"""

import copy
import datetime
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property, partial
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.archive import TournamentArchived, lock_tournament
from core.mail.models import fit_key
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
from core.notifications.archive_prompt import archive_prompts
from core.notifications.audience import Audience, audience
from core.notifications.items import Item, items_by_scope
from core.notifications.message import (
    change_part,
    fill,
    fmt_when,
    has_news,
    reminder_part,
    schedule_path,
)
from core.notifications.passes import queue_new, register_planner

Kind = OutboundEmail.Kind
CAP_WINDOW = datetime.timedelta(hours=1)


def is_urgent(start, now, conf) -> bool:
    """A published change to an item that starts at ``start`` is urgent within the tournament's
    short-notice warning time: its notice is not held for the batching window."""
    return start is not None and start - now <= datetime.timedelta(
        minutes=conf.tournament.schedule_template.short_notice_minutes
    )


def reminder_points(item, rules) -> list[tuple[str, datetime.datetime]]:
    """``[(key, when)]``: every reminder of one item."""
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
    baseline: bool = False  # their first full pass: from now on they are told about changes
    deliveries: list[OutboundEmail] = field(default_factory=list)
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
    now: datetime.datetime
    items: dict[tuple[str, int], list[Item]]
    teams: dict[int, Team]  # every team of a recipient
    changes_last_hour: dict[str, int]
    rules: list
    with_upcoming: bool  # a dry run also lists what is not due yet
    reminders_only: bool  # a pass before the change notices start

    @cached_property
    def reminder_keys(self) -> set[str]:
        """The dedupe keys of every reminder already queued, read when a pass first merges a
        change into a reminder: a reminder whose key is taken is not written again."""
        return set(
            OutboundEmail.objects.filter(
                tournament=self.tournament, dedupe_key__startswith=f"rem:{self.tournament.pk}:"
            ).values_list("dedupe_key", flat=True)
        )


def recipient_items(by_scope: dict[tuple[str, int], list[Item]], aud: Audience) -> dict[str, Item]:
    """``{key: Item}``: this person's own copy of each item they are told about
    (``by_scope`` is ``items_by_scope``)."""
    found: dict[str, Item] = {}
    for team_id in aud.all_team_ids:
        # A follower who is not also a contact of the team only gets its public items.
        contact = team_id in aud.team_ids
        for item in by_scope.get(("team", team_id), []):
            if contact or item.public:
                found[item.key] = item
    for referee_id in aud.referee_ids:
        for item in by_scope.get(("referee", referee_id), []):
            found[item.key] = item
    for scope in aud.extra_scopes:
        for item in by_scope.get(scope, []):
            found[item.key] = item
    return found


TITLE_MAX = 200  # NotifiedItemState.title


class _RecipientPlanner:
    """Plans one recipient (the rules of the module docstring). ``states`` is changed in memory;
    nothing is written."""

    def __init__(self, ctx: TournamentContext, aud: Audience, states: dict, *, is_new: bool):
        self.ctx, self.aud, self.states, self.is_new = ctx, aud, states, is_new
        self.tz = ctx.tz
        self.items = recipient_items(ctx.items, aud)
        self.live = {
            key: item
            for key, item in self.items.items()
            if not item.finished and not (item.start and item.start <= ctx.now)
        }
        self.touched: list[str] = []
        self.plan = RecipientPlan(
            email=aud.email,
            baseline=is_new and not ctx.reminders_only,
            audience_team_ids=aud.all_team_ids,
            recipient_sports={
                ctx.teams[tid].league.league_type for tid in aud.team_ids if tid in ctx.teams
            },
            for_referee=bool(aud.referee_ids),
        )

    def run(self) -> RecipientPlan:
        self._diff_live()
        self._diff_gone()
        if self.ctx.with_upcoming:
            self.plan.pending_changes = [copy.copy(st) for st in self._pending()]
        self._reminders()
        self._changes()
        self.plan.save = [self.states[key] for key in self.touched if key in self.states]
        return self.plan

    def _pending(self) -> list[NotifiedItemState]:
        return [st for st in self.states.values() if st.pending_since]

    # 1-2. baseline or diff

    def _diff_live(self) -> None:
        for key, item in self.live.items():
            st = self.states.get(key)
            existed = st is not None
            if not existed:
                st = self.states[key] = NotifiedItemState(
                    tournament=self.ctx.tournament, email=self.aud.email, item_key=key
                )
            fingerprint = {**item.fp, "_scope": list(item.scope)}
            if self.ctx.reminders_only:  # only the rows of queued reminders are written
                if self.is_new or not existed:  # they know what the reminder says
                    st.title = item.title[:TITLE_MAX]
                    st.notified_fp = st.current_fp = fingerprint
                continue
            self.touched.append(key)
            # A fingerprint stored before end times were part of it: its end is no news.
            if st.notified_fp is not None and "end" not in st.notified_fp and "end" in fingerprint:
                st.notified_fp = {**st.notified_fp, "end": fingerprint["end"]}
            st.title, st.current_fp = item.title[:TITLE_MAX], fingerprint
            if self.is_new and not existed:  # one that exists is from an early reminder
                st.notified_fp, st.pending_since = fingerprint, None
            elif st.notified_fp is None and item.cancelled:
                st.pending_since = None  # never told about it: no news until it is back on
            elif existed and not has_news(st, self.tz):
                st.notified_fp, st.pending_since = fingerprint, None
            else:
                st.pending_since = st.pending_since or self.ctx.now

    def _diff_gone(self) -> None:
        if self.ctx.reminders_only:
            return
        for key, st in list(self.states.items()):
            if key in self.live:
                continue
            item = self.items.get(key)
            started = (st.notified_fp or {}).get("start")
            if item is not None and not item.finished and st.notified_fp is not None:
                # Started but not over: nothing is sent, and a later delay is a change of the
                # time they know, not a new item.
                if st.pending_since:
                    st.pending_since = None
                    self.touched.append(key)
            elif (
                item is not None
                or st.notified_fp is None
                or (started and parse_datetime(started) <= self.ctx.now)
            ):
                self._forget(st)  # finished, started, or never told and now gone
            else:  # gone from the schedule: tell them once
                st.current_fp = None
                st.pending_since = st.pending_since or self.ctx.now
                self.touched.append(key)

    def _forget(self, st) -> None:
        self.plan.delete.append(st)
        del self.states[st.item_key]

    def _know(self, st) -> None:
        """The person knows the item as it is now."""
        if st.current_fp is None:
            self._forget(st)
        else:
            st.notified_fp, st.pending_since = st.current_fp, None

    # 3. reminders

    def _reminders(self) -> None:
        wanted = self.ctx.conf.reminders_enabled and self.aud.optin.reminders
        for key, item in self.live.items():
            if item.cancelled:
                note = "no reminder: cancelled"
            elif item.start is None:
                note = "no reminder: no time yet"
            elif not wanted:
                note = "no reminder: reminders are off"
            else:
                note = self._remind(item, self.states[key])
            self.plan.notes[key] = note

    def _remind(self, item: Item, st: NotifiedItemState) -> str:
        """Queue the reminder of ``item`` that is due, if any; what the lookup says about it."""
        now, stamp = self.ctx.now, item.start.isoformat()
        known = st.reminded_points
        sent = set(known.get("sent", [])) if known.get("start") == stamp else set()
        points = [(k, at) for k, at in reminder_points(item, self.ctx.rules) if k not in sent]
        due = [(k, at) for k, at in points if at <= now]
        later = [(k, at) for k, at in points if at > now]
        if self.ctx.with_upcoming:
            self.plan.upcoming += [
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
                for k, at in later
            ]
        already = f"reminder already sent for {fmt_when(item.start, self.tz)}"
        if not due:
            if later:
                return f"reminder due at {fmt_when(min(at for _, at in later), self.tz)}"
            return already
        # Reminders that fell due together (a late plan, a skipped pass) go out as one: the
        # closest to the start, so nobody gets "1 day before" an hour before.
        point = max(due, key=lambda found: found[1])[0]
        key = f"rem:{self.ctx.tournament.pk}:{self.aud.email}:{item.key}:{stamp}:{point}"
        st.reminded_points = {"start": stamp, "sent": sorted(sent | {k for k, _ in due})}
        st.reminded_for = item.start
        if self.ctx.reminders_only:
            self.touched.append(item.key)
        parts = [reminder_part(item, self.tz)]
        told = {}
        if st.pending_since and self._wants_changes and not self.ctx.reminders_only:
            if fit_key(key) in self.ctx.reminder_keys:
                # Reminded of this start before the item moved away and back: that reminder is
                # not sent twice, so the change goes out as a change notice.
                return already
            parts.append(change_part(st, self.tz, in_reminder=True))
            told["change_from"] = st.notified_fp
            self._know(st)
        self._queue(key, parts, item, {"expires_at": stamp, **told})
        return f"reminder queued for {fmt_when(item.start, self.tz)}"

    # 4. change notices

    @property
    def _wants_changes(self) -> bool:
        return self.ctx.conf.changes_enabled and self.aud.optin.changes

    def _changes(self) -> None:
        if self.ctx.reminders_only:
            return
        pending = sorted(self._pending(), key=lambda st: st.item_key)
        if not pending:
            return
        if not self._wants_changes:
            self.plan.held = "change notices are off for this person or tournament"
        else:
            conf, now = self.ctx.conf, self.ctx.now
            oldest = min(st.pending_since for st in pending)
            release = oldest + datetime.timedelta(minutes=conf.batch_minutes)
            sent = self.ctx.changes_last_hour.get(self.aud.email, 0)
            if now < release and not any(is_urgent(start_of(st), now, conf) for st in pending):
                self.plan.held = f"collecting changes until {fmt_when(release, self.tz)}"
                self.plan.held_until = release
                return
            if sent >= settings.NOTIFY_CHANGES_PER_RECIPIENT_PER_HOUR:
                self.plan.held = "change notices per hour reached: held for the next window"
                return
            key = f"chg:{self.ctx.tournament.pk}:{self.aud.email}:{int(oldest.timestamp())}"
            self._queue(key, [change_part(st, self.tz) for st in pending])
        # Told, or not wanted: then they stay in step, so a later opt-in is not flooded.
        for st in pending:
            self._know(st)

    # the mail

    def _queue(self, key: str, parts: list[dict], item: Item | None = None, extra=()) -> None:
        ctx, aud = self.ctx, self.aud
        about = [ctx.teams[tid] for tid in sorted(aud.all_team_ids) if tid in ctx.teams]
        sport, team_name = OutboundEmail.sport_and_name(about, for_referee=self.plan.for_referee)
        mail = OutboundEmail(
            tournament=ctx.tournament,
            to_email=aud.email,
            team=about[0] if len(about) == 1 else None,
            sport=sport,
            team_name=team_name,
            for_referee=self.plan.for_referee,
            payload={
                "link_path": schedule_path(ctx.tournament, about[0])
                if about
                else reverse("tournament:my_matches", kwargs={"slug": ctx.tournament.slug}),
                "link_label": "Open your schedule",
                "recipient_sports": dict.fromkeys(self.plan.recipient_sports, True),
                **dict(extra),
            },
            send_after=ctx.now,
            dedupe_key=fit_key(key),
            item_kind=item.category if item else "",
            item_key=item.key if item else "",
        )
        fill(mail, aud, parts, ctx.teams, item)
        self.plan.deliveries.append(mail)


def start_of(st: NotifiedItemState) -> datetime.datetime | None:
    """When the item starts, or started for the person if it is gone."""
    start = (st.current_fp or st.notified_fp or {}).get("start")
    return parse_datetime(start) if start else None


# --- one tournament ------------------------------------------------------------------------


def _context(tournament, conf, now, reach, *, with_upcoming, reminders_only) -> TournamentContext:
    recent = OutboundEmail.objects.filter(tournament=tournament, kind=Kind.CHANGE).filter(
        Q(sent_at__gt=now - CAP_WINDOW)
        | Q(status__in=["queued", "sending"], created_at__gt=now - CAP_WINDOW)
    )
    team_ids = {tid for aud in reach.values() for tid in aud.all_team_ids}
    return TournamentContext(
        tournament,
        conf,
        tournament_tz(tournament),
        now,
        items_by_scope(tournament),
        teams=Team.objects.select_related("league").in_bulk(team_ids),
        changes_last_hour=Counter(recent.values_list("to_email", flat=True)),
        rules=reminders.load_rules(tournament, include_seed=conf._state.adding),
        with_upcoming=with_upcoming,
        reminders_only=reminders_only,
    )


def plan_tournament(
    tournament, now=None, *, only_email=None, dry_run=False, conf=None, reminders_only=False
) -> list[RecipientPlan]:
    """Plan (and, unless ``dry_run``, write) one tournament. Safe to race: it locks the
    settings row (``skip_locked``) and the tournament row, and deliveries are unique by
    ``dedupe_key``. A dry run may be given the settings to plan under (``conf``, unsaved).
    ``reminders_only``: a pass before the change notices start (``_plan_in_window``)."""
    now = now or timezone.now()
    if dry_run:
        if tournament.is_archived:
            return []
        return _run(
            tournament, now, only_email, write=False, conf=conf, reminders_only=reminders_only
        )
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
            return _run(
                tournament, now, only_email, write=True, conf=conf, reminders_only=reminders_only
            )
    except TournamentArchived:
        return []


def _run(
    tournament, now, only_email, *, write, conf=None, reminders_only=False
) -> list[RecipientPlan]:
    conf = conf or NotificationSettings.objects.filter(tournament=tournament).first()
    if conf is None:
        return []
    reach = audience(tournament, conf=conf)
    if only_email is not None:
        reach = {e: a for e, a in reach.items() if e == only_email.strip().lower()}
    if not reach:
        return []
    ctx = _context(
        tournament, conf, now, reach, with_upcoming=not write, reminders_only=reminders_only
    )
    all_states: dict[str, dict[str, NotifiedItemState]] = {}
    for st in NotifiedItemState.objects.filter(tournament=tournament, channel="email"):
        all_states.setdefault(st.email, {})[st.item_key] = st
    known = set(
        NotificationRecipientState.objects.filter(
            tournament=tournament, channel="email"
        ).values_list("email", flat=True)
    )
    plans = [
        _RecipientPlanner(ctx, aud, all_states.get(email, {}), is_new=email not in known).run()
        for email, aud in sorted(reach.items())
    ]
    if write:
        _write(tournament, plans, now)
    return plans


def _write(tournament, plans, now) -> None:
    NotificationRecipientState.objects.bulk_create(
        [
            NotificationRecipientState(
                tournament=tournament, email=p.email, channel="email", baselined_at=now
            )
            for p in plans
            if p.baseline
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
    created = queue_new([d for p in plans for d in p.deliveries])
    if not created:
        return
    team_ids = {plan.email: plan.audience_team_ids for plan in plans}
    through = OutboundEmail.teams.through
    links = [
        through(outboundemail_id=d.pk, team_id=tid) for d in created for tid in team_ids[d.to_email]
    ]
    through.objects.bulk_create(links, ignore_conflicts=True)


# --- the pass's planner -----------------------------------------------------------------------


def _plan_in_window(tournament, now, *, dry_run) -> list[OutboundEmail]:
    """Plan one tournament with notifications on, to one day after its end. Everything is planned
    from one day before its start; before that, from the first moment a reminder can be due (the
    longest time before the start, or an earlier fixed time), only reminders."""
    conf = getattr(tournament, "notification_settings", None)
    if conf is None or not conf.enabled:
        return []
    one_day = datetime.timedelta(days=1)
    today = now.astimezone(tournament_tz(tournament)).date()
    if today > tournament.end_date + one_day:
        return []
    opens = tournament.start_date - datetime.timedelta(minutes=reminders.MAX_MINUTES)
    if today < opens and not any(
        when <= now
        for rule in reminders.load_rules(tournament)
        for when in reminders.fixed_times(rule.reminders)
    ):
        return []
    reminders_only = today < tournament.start_date - one_day
    if not dry_run and not reminders_only:
        optins.enroll_unactivated_referees(tournament)  # no-op unless the setting is on
    plans = plan_tournament(tournament, now, dry_run=dry_run, reminders_only=reminders_only)
    return [mail for plan in plans for mail in plan.deliveries]


register_planner(
    "planning",
    partial(_plan_in_window, dry_run=True),
    write=partial(_plan_in_window, dry_run=False),
)
register_planner("archive prompt", archive_prompts)
