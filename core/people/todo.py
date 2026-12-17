"""The volunteer to-dos of the tournament's list (Shape 9): one item for each application that
waits for the viewer's decision, each enquiry that waits for a reply, and each rejection notice
nobody has sent, oldest first.

An item is made only for a viewer who may act on it, by the rules of the page that acts on it:

- applications: the Waiting ones they may approve, and the Held ones they may confirm
  (``core.people.approvers.awaiting_approval``, as the approvers' daily digest counts them);
- enquiries: those they see on the Enquiries page (``core.enquiries.access``) that wait for an
  answer;
- rejection notices: those of applicants they approve for (``approver_sides``), who handle them.

A dismissal is stored per viewer (``TodoItem.covers``): an organizer's dismissal hides nothing from
a committee. A dismissed enquiry comes back when the asker writes again.
``core.setup.todo.tournament_todo`` adds the items to the tournament-wide group; the dashboard's
``?todo=`` filter picks one of :data:`CATEGORIES`.
"""

from __future__ import annotations

from datetime import datetime
from functools import cache, partial

from django.db.models import Max, Q
from django.urls import reverse

from core.enquiries import access
from core.enquiries.models import EnquiryMessage
from core.mail.volunteer_texts import open_rejection_notices
from core.people.approvers import (
    approver_sides,
    approves_any,
    awaiting_approval,
    group_sides,
    waiting_applications,
)
from core.people.models import Person, share_leagues
from core.roles import Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem

_PREFIX = "volunteers:"
#: The ``?todo=`` value that shows every volunteer item.
ALL = "volunteers"
#: The dashboard's ``?todo=`` choices for these items: ``(value, label)``. Every other value is the
#: category in an item's key (``volunteers:<category>:<id>``).
CATEGORIES = (
    (ALL, "All volunteer to-dos"),
    ("applications", "Applications"),
    ("held", "Held applications"),
    ("enquiries", "Enquiries"),
    ("notices", "Rejection notices"),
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
    url = _Urls(ctx)
    groups = cache(partial(group_sides, user, ctx.tournament))
    # Most staff (scorers, referees) approve nothing: skip loading the applications for them.
    approver = approves_any(ctx.staff, groups)
    found = [
        *(_applications(ctx, user, url) if approver else ()),
        *_enquiries(ctx, url),
        *(_notices(ctx, user, url, groups) if approver else ()),
    ]
    # An application without applied_at (added before it was recorded) goes last.
    found.sort(key=lambda dated: (dated[0] is None, dated[0] or ctx.now))
    return [item for _since, item in found]


class _Urls:
    def __init__(self, ctx: TodoContext):
        self.slug = ctx.tournament.slug
        #: The Volunteer applications pages need ``staff.grant``; an approval group member
        #: decides on the dashboard instead.
        self.lists = Cap.STAFF_GRANT in ctx.staff.caps()

    def __call__(self, name: str, **kwargs) -> str:
        return reverse(f"tournament:{name}", kwargs={"slug": self.slug, **kwargs})


def _item(ctx: TodoContext, category: str, pk: int, *, title: str, hint: str, url: str, cover=""):
    # The viewer's id in the key a dismissal stores: an organizer's dismissal hides nothing from
    # a committee that sees the same item.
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
        due=None,
        done=False,
        step=f"volunteer_{category}",
        covers=(f"{_PREFIX}u{ctx.user.pk}:{category}:{pk}{cover}",),
    )


def _day(ctx: TodoContext, when: datetime) -> str:
    local = when.astimezone(ctx.tz)
    return f"{local:%a} {local.day} {local:%b}"


def _applications(ctx: TodoContext, user, url: _Urls):
    waiting, holders = waiting_applications(ctx.tournament)
    for person in awaiting_approval(user, ctx.tournament, ctx.staff, waiting, holders, ctx.now):
        held = person.status == Person.Status.HELD
        tab = "applications_held" if held else "applications"
        applied = f"Applied {_day(ctx, person.applied_at)}. " if person.applied_at else ""
        yield (
            person.applied_at,
            _item(
                ctx,
                "held" if held else "applications",
                person.pk,
                title=(
                    f"Held application from {person.full_name} waits for your confirmation"
                    if held
                    else f"Application from {person.full_name} waits for your decision"
                ),
                hint=applied + ("Confirm or veto it." if held else "Approve or veto it."),
                url=(
                    f"{url(tab)}#person-{person.pk}" if url.lists else url("dashboard") + "#decide"
                ),
            ),
        )


def _enquiries(ctx: TodoContext, url: _Urls):
    if Cap.VOLUNTEERS_MANAGE not in ctx.staff.caps():
        return  # the Enquiries page's gate
    inbound = Q(messages__kind=EnquiryMessage.Kind.INBOUND)
    waiting = (
        access.awaiting_reply(access.visible(ctx.tournament, ctx.staff))
        .annotate(
            last_in=Max("messages__pk", filter=inbound),
            asked_at=Max("messages__created_at", filter=inbound),
        )
        .only("subject", "from_name", "from_email", "created_at")
    )
    for enquiry in waiting:
        since = enquiry.asked_at or enquiry.created_at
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
                hint=f"Waiting since {_day(ctx, since)}.",
                url=url("mail_enquiry_detail", pk=enquiry.pk),
                # Covers the asker's last message: writing again brings a dismissed item back.
                cover=f":{enquiry.last_in}",
            ),
        )


def _notices(ctx: TodoContext, user, url: _Urls, groups):
    notices = list(
        open_rejection_notices(ctx.tournament)
        .select_related("person__join_link")
        .prefetch_related("person__join_link__roles")
    )
    share_leagues((notice.person for notice in notices), ctx.tournament)
    for notice in notices:
        if not approver_sides(user, ctx.tournament, ctx.staff, notice.person, groups=groups):
            continue
        yield (
            notice.created_at,
            _item(
                ctx,
                "notices",
                notice.pk,
                title=f"Rejection notice to {notice.person.full_name} not sent",
                # The skip view keeps a skipped notice open: it stays here until it is sent.
                hint=(
                    f"Vetoed {_day(ctx, notice.created_at)}. "
                    "A skipped notice stays here until it is sent."
                ),
                url=url("application_rejection", pk=notice.person_id),
            ),
        )
