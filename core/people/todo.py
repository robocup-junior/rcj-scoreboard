"""The volunteer to-dos of the tournament's list (Shape 9): one item for each application that
waits for the viewer's decision, each enquiry that waits for a reply, each "Not accepted" e-mail
nobody has checked and sent, each request to retract an application, each accepted volunteer whose
changed application nobody has looked at, each bed whose block no longer matches its volunteer's
roles, each accepted volunteer who does not meet what one of their roles asks for, and one line
each for registration problems, accommodation forms to confirm and volunteers who have not turned
up (for the organizers and the LOC).

An item is made only for a viewer who may act on it, by the rules of the page that acts on it:

- applications: those they decide now (``core.people.approvers.awaiting_approval``, as the daily
  digest counts them);
- enquiries: those they see on the Enquiries page (``core.enquiries.access``) that wait for an
  answer, marked with whom they are assigned to;
- "Not accepted" e-mails, requests to retract, bed blocks, registration and accommodation: the
  organizers;
- changed applications: those of accepted volunteers they decide on
  (``decidable_applications``), who settle the change on the Accepted tab;
- unmet requirements: for the organizers, and a league committee for its leagues' roles; one
  item per person (``core.people.role_shortfalls``, which also draws the "!" after the name).

Each item is due by the tournament's response time for its kind (``core.people.response_times``);
a bed block has no due time (nothing records when the role changed), and neither has an unmet
requirement (accepting it is fine). A dismissal
is stored per viewer
(``TodoItem.covers``): an organizer's dismissal hides nothing from a committee. A committee
dismisses only unmet requirements; the rest are the organizers' to dismiss. A dismissed
enquiry comes back when the asker writes again. ``core.setup.todo.tournament_todo`` adds the
items to those no single league owns; the dashboard's ``?todo=`` filter picks one of
:data:`CATEGORIES`. A dismissed bed block comes back when the roles name other blocks, and a
dismissed unmet requirement when the requirement or the person's value changes or another role
falls short.

Each item counts for the leagues of its application (``TodoItem.leagues``, the dashboard's tags
and League filter): those the wishes name and every league of a sport they name without one of
its leagues (a Referee wish: Soccer). A changed application also counts for the leagues wished
for when it was accepted. An enquiry about a league counts for that sport's leagues; any other
counts for the whole tournament. An unmet requirement counts for its roles' leagues.

A new kind of item is a source function in :data:`_SOURCES`, an entry in :data:`CATEGORIES`, and
its response time (``core.people.response_times.KINDS``) when something dates it.
"""

from __future__ import annotations

from datetime import datetime
from functools import cache, cached_property, partial
from hashlib import sha256

from django.db.models import F, Max, Q, Value
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce
from django.urls import reverse

from core.enquiries import access
from core.enquiries.models import Enquiry, EnquiryMessage
from core.models import League
from core.people import response_times
from core.people.accommodation import State as BedState
from core.people.accommodation import astray_where, beds_astray, open_requests
from core.people.applications import decidable_applications, waiting_tab
from core.people.approvers import (
    approves_any,
    awaiting_approval,
    is_exec,
    loc_regions,
    seat_for,
    waiting_applications,
)
from core.people.models import Person, share_leagues
from core.people.onsite import late_ids
from core.people.registration import case_rows, offered
from core.people.registration_models import RegistrationCase
from core.people.rejection_notice import open_rejection_notices
from core.people.role_shortfalls import RoleShortfalls
from core.roles import Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.web.saved_filters import ONCE_PARAM

_PREFIX = "volunteers:"
#: The ``?todo=`` value that shows every volunteer item.
ALL = "volunteers"
#: The dashboard's ``?todo=`` choices for these items: ``(value, label)``. Every other value is the
#: category in an item's key (``volunteers:<category>:<id>``).
CATEGORIES = (
    (ALL, "All volunteer to-dos"),
    ("applications", "Applications"),
    ("enquiries", "Enquiries"),
    ("notices", "“Not accepted” emails"),
    ("retractions", "Requests to retract"),
    ("changes", "Changed applications"),
    ("blocks", "Bed blocks to check"),
    ("requirements", "Unmet role requirements"),
    ("registration", "Registration"),
    ("accommodation", "Accommodation"),
    ("arrivals", "Volunteers who have not turned up"),
)


def is_volunteer_item(item: TodoItem) -> bool:
    return item.key.startswith(_PREFIX)


def in_category(item: TodoItem, value: str) -> bool:
    """Whether ``item`` belongs to the :data:`CATEGORIES` entry ``value``."""
    if not is_volunteer_item(item):
        return False
    return value == ALL or item.key.split(":")[1] == value


def items(ctx: TodoContext) -> list[TodoItem]:
    """The viewer's (``ctx.user``) volunteer items, oldest first; none without a signed-in
    viewer."""
    user = ctx.user
    if ctx.staff is None or user is None or not user.is_authenticated:
        return []
    viewer = _Viewer(ctx)
    found = [dated for source in _SOURCES for dated in source(ctx, viewer)]
    # An application without applied_at (added before it was recorded) goes last.
    found.sort(key=lambda dated: (dated[0] is None, dated[0] or ctx.now))
    return [item for _since, item in found]


def open_count(tournament, staff, user) -> int:
    """How many volunteer items ``user`` has open (not dismissed): the number next to the
    dashboard link on the Volunteer applications page."""
    ctx = TodoContext.load(tournament, staff=staff, leagues=[], setup=False, user=user)
    return sum(1 for item in items(ctx) if not item.dismissed)


class _Viewer:
    """What the sources ask about the viewer, worked out once per list."""

    def __init__(self, ctx: TodoContext):
        self.user = ctx.user
        self.slug = ctx.tournament.slug
        self.lists = Cap.STAFF_GRANT in ctx.staff.caps()
        self.regions = cache(partial(loc_regions, ctx.user, ctx.tournament))
        self.exec = is_exec(ctx.staff)
        # Most staff (scorers, referees) approve nothing: the approvers' sources load nothing
        # for them.
        self.approver = approves_any(ctx.staff, self.regions)
        self.tournament = ctx.tournament

    @property
    def confirms_beds(self) -> bool:
        """The organizers and the LOC (``accommodation.confirms_beds``)."""
        return self.exec or self.regions() is not None

    def url(self, name: str, **kwargs) -> str:
        return reverse(f"tournament:{name}", kwargs={"slug": self.slug, **kwargs})

    @cached_property
    def leagues(self) -> list[League]:
        """The tournament's leagues in their order, read when an item first needs them."""
        return list(self.tournament.leagues.order_by("order", "name"))

    def counts_for(self, leagues, sports) -> dict:
        """Expand sport-wide wishes into all their leagues in tournament order."""
        ids = {league.pk for league in leagues}
        return {
            "leagues": tuple(
                league
                for league in self.leagues
                if league.pk in ids or league.league_type in sports
            ),
            "sports": tuple(value for value, _ in League.Type.ordered_choices() if value in sports),
        }

    def wished(self, person, *also) -> dict:
        """The ``leagues`` and ``sports`` of an item about ``person``'s application: what their
        wishes and join link name (``Person.wish_leagues``, ``wished_sports``), and what each
        list of wishes in ``also`` names (the copy taken when they were accepted)."""
        leagues, sports = [], set()
        for wishes in (None, *also):
            # A named league narrows only its own snapshot. An earlier offer for the
            # whole sport must still appear under every league it previously covered.
            named = person.wish_leagues(wishes=wishes)
            leagues.extend(named)
            sports |= person.wished_sports(wishes=wishes) - {league.league_type for league in named}
        return self.counts_for(leagues, sports)


def _row_url(viewer: _Viewer, tab: str, person) -> str:
    """The person's row on the Applications tab ``tab``. The viewer's saved filter could hide the
    row: an empty search turns it off for this visit alone (``?once=1``), and it stays saved."""
    return f"{viewer.url(tab)}?q=&{ONCE_PARAM}=1#person-{person.pk}"


def _item(
    ctx: TodoContext,
    category: str,
    pk: int | str,
    *,
    title: str,
    hint: str,
    url: str,
    due: datetime | None,
    covers: tuple[str, ...] = ("",),
    leagues: tuple[League, ...] = (),
    sports: tuple[str, ...] = (),
    own_dismissal: bool = False,
):
    # The viewer's id in the key a dismissal stores: an organizer's dismissal hides nothing from
    # a committee that sees the same item. Several covers: dismissed while every one of them is.
    return ctx.item(
        key=f"{_PREFIX}{category}:{pk}",
        league=None,
        stage=None,
        phase=PHASE_SETUP + 8,
        title=title,
        hint=hint,
        url=url,
        cap=None,
        required=True,
        due=due,
        done=False,
        step=f"volunteer_{category}",
        covers=tuple(f"{_PREFIX}u{ctx.user.pk}:{category}:{pk}{cover}" for cover in covers),
        leagues=leagues,
        sports=sports,
        own_dismissal=own_dismissal,
        # Due on a tournament day: "During the event" rather than "Before the event".
        during_event=due is not None and due.astimezone(ctx.tz).date() >= ctx.tournament.start_date,
    )


def _due(ctx: TodoContext, kind: str, since: datetime | None) -> datetime | None:
    return response_times.due(ctx.tournament, kind, since, ctx.tz)


def _day(ctx: TodoContext, when: datetime) -> str:
    local = when.astimezone(ctx.tz)
    return f"{local:%a} {local.day} {local:%b}"


#: The user fields :func:`_name` reads.
_USER = ("first_name", "last_name", "email")


def _name(user) -> str:
    return user.get_full_name() or user.email


def _applications(ctx: TodoContext, viewer: _Viewer):
    if not viewer.approver:
        return
    waiting = waiting_applications(ctx.tournament)
    chosen = []
    for person in awaiting_approval(viewer.user, ctx.tournament, ctx.staff, waiting):
        if person.chosen_at:
            chosen.append(person)
            continue
        applied = f"Applied {_day(ctx, person.applied_at)}. " if person.applied_at else ""
        back = "The committee or the LOC handed it back. " if person.handed_back_at else ""
        yield (
            person.applied_at,
            _item(
                ctx,
                "applications",
                person.pk,
                title=f"Application from {person.full_name} waits for your decision",
                hint=f"{applied}{back}Accept it, ask a question or pass it on.",
                url=(
                    _row_url(viewer, waiting_tab(ctx.staff, person), person)
                    if viewer.lists
                    else viewer.url("dashboard") + "#decide"
                ),
                due=_due(ctx, "applications", person.applied_at),
                **viewer.wished(person),
            ),
        )
    if chosen:  # one line for them all: the page sends them together
        since = min(person.chosen_at for person in chosen)
        many = len(chosen)
        yield (
            since,
            _item(
                ctx,
                "applications",
                f"emails-{max(person.pk for person in chosen)}",
                title=f"{many} acceptance email{'' if many == 1 else 's'} to send",
                hint="These volunteers were accepted, and nobody told them yet.",
                url=viewer.url("applications_emails"),
                due=_due(ctx, "applications", since),
            ),
        )


def _enquiries(ctx: TodoContext, viewer: _Viewer):
    if Cap.VOLUNTEERS_MANAGE not in ctx.staff.caps():
        return  # the Enquiries page's gate
    waiting = (
        access.with_waiting_since(access.awaiting_reply(access.visible(ctx.tournament, ctx.staff)))
        .annotate(last_in=Max("messages__pk", filter=Q(messages__kind=EnquiryMessage.Kind.INBOUND)))
        .select_related("assignee", "unassigned_from")
        .only(
            "subject",
            "from_name",
            "from_email",
            "category",
            "sport",
            "created_at",
            "assignee",
            "unassigned_from",
            *(f"{fk}__{part}" for fk in ("assignee", "unassigned_from") for part in _USER),
        )
    )
    for enquiry in waiting:
        since = enquiry.waiting_since
        hint = f"Waiting since {_day(ctx, since)}."
        if enquiry.assignee is not None:
            hint += f" Assigned to {_name(enquiry.assignee)}."
        elif enquiry.unassigned_from is not None:
            hint += f" No longer assigned to {_name(enquiry.unassigned_from)}: it was overdue."
        yield (
            since,
            _item(
                ctx,
                "enquiries",
                enquiry.pk,
                title=(
                    f"Question from {enquiry.from_name or enquiry.from_email} waits for a reply: "
                    f"{enquiry.subject}"
                ),
                hint=hint,
                url=viewer.url("mail_enquiry_detail", pk=enquiry.pk),
                due=_due(ctx, "enquiries", since),
                # Covers the asker's last message: writing again brings a dismissed item back.
                covers=(f":{enquiry.last_in}",),
                **viewer.counts_for(
                    (),
                    {enquiry.sport}
                    if enquiry.category == Enquiry.Category.LEAGUE and enquiry.sport
                    else (),
                ),
            ),
        )


def _notices(ctx: TodoContext, viewer: _Viewer):
    if not viewer.exec:
        return  # the organizers check it and send it
    notices = list(
        open_rejection_notices(ctx.tournament)
        .select_related("person__join_link", "skipped_by", "skip_asked")
        .prefetch_related("person__join_link__roles")
    )
    share_leagues((notice.person for notice in notices), ctx.tournament)
    for notice in notices:
        yield (
            notice.created_at,
            _item(
                ctx,
                "notices",
                notice.pk,
                title=f"“Not accepted” email to {notice.person.full_name} not sent",
                hint=_notice_hint(ctx, viewer, notice),
                url=viewer.url("application_rejection", pk=notice.person_id),
                # A skipped notice keeps its due time: skipping is no answer to the applicant.
                due=_due(ctx, "notices", notice.created_at),
                **viewer.wished(notice.person),
            ),
        )


def _notice_hint(ctx: TodoContext, viewer: _Viewer, notice) -> str:
    vetoed = f"Not accepted on {_day(ctx, notice.created_at)}."
    if notice.notice_state != notice.NoticeState.SKIPPED:
        return vetoed
    who = f" by {_name(notice.skipped_by)}" if notice.skipped_by is not None else ""
    note = notice.skip_note.strip()
    if note and note[-1] not in ".!?":
        note += "."
    parts = [vetoed, f"Skipped{who}: {note}" if note else f"Skipped{who}."]
    if notice.skip_asked is not None:
        asked = "you" if notice.skip_asked_id == viewer.user.pk else _name(notice.skip_asked)
        parts.append(f"Asked {asked} to look.")
    return " ".join(parts)


def _retractions(ctx: TodoContext, viewer: _Viewer):
    if Cap.TOURNAMENT_VOLUNTEERS_MANAGE not in ctx.staff.caps():
        return  # who may delete an application
    requests = share_leagues(
        ctx.tournament.people.filter(retraction_requested_at__isnull=False)
        .exclude(user=viewer.user)
        .prefetch_related("join_link__roles")
        .only("first_name", "last_name", "retraction_requested_at", "preferred_roles", "join_link"),
        ctx.tournament,
    )
    for person in requests:
        since = person.retraction_requested_at
        yield (
            since,
            _item(
                ctx,
                "retractions",
                person.pk,
                title=f"{person.full_name} asks to retract their application",
                hint=f"Asked {_day(ctx, since)}. Delete the application or talk to them.",
                url=viewer.url("application_delete", pk=person.pk),
                due=_due(ctx, "retractions", since),
                **viewer.wished(person),
            ),
        )


def _changes(ctx: TodoContext, viewer: _Viewer):
    if not (viewer.approver and viewer.lists):
        return  # the Accepted tab settles a change
    # A cheap superset of the changed ones; decidable_applications tells them for sure. Referee
    # answers that differ from the decided copy hold every open referee row, also one whose change
    # predates referee_answers_changed_at.
    unread_note = ~Q(application_note=Coalesce(KT("application_decided__note"), Value("")))
    changed = (
        ctx.tournament.people.filter(status=Person.Status.APPROVED)
        .filter(
            Q(wishes_changed_at__isnull=False)
            | ~Q(referee_answers=F("referee_answers_decided"))
            | unread_note
        )
        .exclude(user=viewer.user)
        .order_by("pk")
    )
    for person in decidable_applications(viewer.user, ctx.tournament, ctx.staff, changed):
        if not person.updated or not seat_for(
            viewer.user, ctx.tournament, ctx.staff, person, regions=viewer.regions
        ):
            continue
        what = [
            label
            for label, shown in (
                ("wishes", person.wishes_changed),
                ("referee answers", person.referee_updated),
                ("note", person.note_unread),
            )
            if shown
        ]
        # A change made before its time was kept (migration 0012) counts from the decision.
        fallback = person.decided_at or person.applied_at
        times = [
            when or fallback
            for when, shown in (
                (person.wishes_changed_at, person.wishes_changed),
                (person.referee_answers_changed_at, person.referee_updated),
                (person.note_changed_at, person.note_unread),
            )
            if shown
        ]
        since = min((when for when in times if when is not None), default=None)
        on = f" on {_day(ctx, since)}" if since else ""
        yield (
            since,
            _item(
                ctx,
                "changes",
                person.pk,
                title=f"{person.full_name} changed their application after it was accepted",
                hint=f"Changed their {' and '.join(what)}{on}. Look at it on the Accepted tab.",
                url=_row_url(viewer, "applications_approved", person),
                due=_due(ctx, "changes", since),
                # The leagues wished for when accepted count too: those committees settle it.
                **viewer.wished(person, (person.application_decided or {}).get("wishes", [])),
            ),
        )


def _blocks(ctx: TodoContext, viewer: _Viewer):
    if not viewer.confirms_beds:
        return
    for bed, block, names in beds_astray(ctx.tournament):
        theirs = " and ".join(names)
        yield (
            bed.created_at,
            _item(
                ctx,
                "blocks",
                bed.person_id,
                title=f"{bed.person.full_name}'s bed block no longer matches their roles",
                hint=(
                    f"Their bed is in {astray_where(bed, block)}; their roles name {theirs}. "
                    'Keep it, or move the bed with "Confirm with changes".'
                ),
                url=viewer.url("accommodation_confirm", pk=bed.person_id),
                due=None,
                # Covers the blocks: a dismissed item comes back when the roles name others.
                covers=(f":{block.pk}:{theirs}",),
            ),
        )


def _requirements(ctx: TodoContext, viewer: _Viewer):
    for short in RoleShortfalls(ctx.tournament, ctx.staff).by_person.values():
        roles = " and ".join(role.label for role in short.roles)
        yield (
            short.since,
            _item(
                ctx,
                "requirements",
                short.person.pk,
                title=f"{short.person.full_name} does not meet the requirements of {roles}",
                hint=f"{short.text} Change the role, correct their details, or dismiss to accept it.",
                url=viewer.url("person_edit", pk=short.person.pk),
                due=None,
                # One cover per warning, so solving one of two brings nothing back. A digest keeps the
                # key short; it does not hide the age, which can be guessed from it.
                covers=tuple(f":{sha256(text.encode()).hexdigest()[:16]}" for text in short.texts),
                own_dismissal=True,
                **viewer.counts_for(
                    [role.league for role in short.roles if role.league_id],
                    {role.sport for role in short.roles if role.sport and not role.league_id},
                ),
            ),
        )


def _registration(ctx: TodoContext, viewer: _Viewer):
    if not (viewer.exec and offered(ctx.tournament)):
        return
    rows = case_rows(ctx.tournament)
    problems = sum(row.state == RegistrationCase.State.PROBLEM for row in rows)
    overdue = sum(row.overdue for row in rows)
    starting = sum(row.state == RegistrationCase.State.REQUESTED for row in rows)
    for pk, count, title, hint in (
        (1, problems, "with a registration problem", "Their name or address differs in Cvent."),
        (2, overdue, "past the registration deadline", "Give them more time, or withdraw them."),
        (3, starting, "not in Cvent yet", "Export the Cvent file and upload it."),
    ):
        if count:
            yield _summary(ctx, viewer, "registration", pk, count, title, hint)


def _accommodation(ctx: TodoContext, viewer: _Viewer):
    if not (viewer.confirms_beds and ctx.tournament.accommodation_enabled):
        return
    asked = open_requests(ctx.tournament).filter(state=BedState.ASKED).count()
    waiting = ctx.tournament.people.filter(
        status=Person.Status.APPROVED, accommodation_support=True, accommodation__isnull=True
    ).count()
    if asked:
        hint = "Check their travel and confirm the bed."
        yield _summary(ctx, viewer, "accommodation", 1, asked, "waiting for a bed", hint)
    if waiting:
        hint = "They asked for accommodation support."
        title = "without an accommodation form"
        yield _summary(ctx, viewer, "accommodation", 2, waiting, title, hint)


def _arrivals(ctx: TodoContext, viewer: _Viewer):
    if not viewer.confirms_beds:  # the organizers and the LOC, who also mark the no-shows
        return
    if late := len(late_ids(ctx.tournament, ctx.now)):
        have = "has" if late == 1 else "have"
        hint = "Get in touch with them. From the day after, you can mark them as a no-show."
        title = f"{have} not turned up"
        url = f"{viewer.url('onsite')}?show=late&{ONCE_PARAM}=1"
        yield _summary(ctx, viewer, "arrivals", 1, late, title, hint, url=url)


def _summary(ctx, viewer, category, pk, count, title, hint, *, url=""):
    """One line for ``count`` volunteers; dismissed, it comes back when the number changes."""
    return (
        ctx.now,
        _item(
            ctx,
            category,
            pk,
            title=f"{count} volunteer{'' if count == 1 else 's'} {title}",
            hint=hint,
            url=url or viewer.url(category),
            due=None,
            covers=(f":{count}",),
        ),
    )


#: Where the items come from, each a generator of ``(since, item)``.
_SOURCES = (
    _applications,
    _enquiries,
    _notices,
    _retractions,
    _changes,
    _blocks,
    _requirements,
    _registration,
    _accommodation,
    _arrivals,
)
