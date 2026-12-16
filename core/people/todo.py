"""The volunteer to-dos of the tournament's list (Shape 9): applications that wait for the
viewer's decision, questions that wait for a reply, and rejection notices nobody has sent.

Each item counts only what the viewer may act on, by the rules of the page that acts on it:

- applications: the Waiting ones they may approve, and in a second item the Held ones they may
  confirm (``core.people.approvers.awaiting_approval``, as the approvers' daily digest counts
  them), so each count matches the tab its item opens;
- questions: the enquiries they see on the Enquiries page (``core.enquiries.access``) that wait
  for an answer;
- rejection notices: those of applicants they approve for (``approver_sides``), who handle them.

An item no one could act on is not made, so it never reaches the list. A dismissal is stored per
viewer and per application, question and notice (``TodoItem.covers``): an organizer's dismissal
hides nothing from a committee, and a new application, message or veto brings the item back.
``core.setup.todo.tournament_todo`` adds them to the tournament-wide group.
"""

from __future__ import annotations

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

#: The value of the dashboard's ``?todo=`` that shows only these items.
FILTER = "volunteers"
_PREFIX = "volunteers:"


def is_volunteer_item(item: TodoItem) -> bool:
    return item.key.startswith(_PREFIX)


def items(ctx: TodoContext) -> list[TodoItem]:
    """The viewer's (``ctx.user``) volunteer items; none without a signed-in viewer."""
    user = ctx.user
    if ctx.staff is None or user is None or not user.is_authenticated:
        return []
    url = _Urls(ctx)
    groups = cache(partial(group_sides, user, ctx.tournament))
    # Most staff (scorers, referees) approve nothing: skip loading the applications for them.
    approver = approves_any(ctx.staff, groups)
    found = [
        *(_applications(ctx, user, url) if approver else ()),
        _questions(ctx, url),
        _notices(ctx, user, url, groups) if approver else None,
    ]
    return [item for item in found if item is not None]


class _Urls:
    def __init__(self, ctx: TodoContext):
        self.slug = ctx.tournament.slug
        #: The Volunteer applications pages need ``staff.grant``; an approval group member
        #: decides on the dashboard instead.
        self.lists = Cap.STAFF_GRANT in ctx.staff.caps()

    def __call__(self, name: str, **kwargs) -> str:
        return reverse(f"tournament:{name}", kwargs={"slug": self.slug, **kwargs})


def _item(ctx: TodoContext, what: str, *, title: str, hint: str, url: str, covers):
    # The viewer's id in every key: each viewer counts their own share and dismisses only it.
    mine = f"{_PREFIX}u{ctx.user.pk}:"
    return ctx.item(
        key=f"{_PREFIX}{what}",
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
        step=f"volunteer_{what}",
        covers=tuple(mine + cover for cover in covers),
    )


def _applications(ctx: TodoContext, user, url: _Urls) -> list[TodoItem | None]:
    waiting, holders = waiting_applications(ctx.tournament)
    theirs = awaiting_approval(user, ctx.tournament, ctx.staff, waiting, holders, ctx.now)
    held = [person for person in theirs if person.status == Person.Status.HELD]
    applied = [person for person in theirs if person.status != Person.Status.HELD]
    return [
        _decisions(
            ctx,
            url,
            applied,
            "applications",
            tab="applications",
            title="application",
            verb="for your decision",
            hint="Approve or veto them.",
        ),
        _decisions(
            ctx,
            url,
            held,
            "held",
            tab="applications_held",
            title="held application",
            verb="for your confirmation",
            hint="Confirm or veto them.",
        ),
    ]


def _decisions(ctx, url: _Urls, people, what, *, tab, title, verb, hint) -> TodoItem | None:
    """One item of :func:`_applications`, opening the tab that lists exactly ``people``."""
    if not people:
        return None
    n = len(people)
    return _item(
        ctx,
        what,
        title=f"{n} {title}{'s wait' if n != 1 else ' waits'} {verb}",
        hint=hint,
        url=url(tab) if url.lists else url("dashboard") + "#decide",
        covers=(f"{what}:{person.pk}" for person in people),
    )


def _questions(ctx: TodoContext, url: _Urls) -> TodoItem | None:
    if Cap.VOLUNTEERS_MANAGE not in ctx.staff.caps():
        return None  # the Enquiries page's gate
    # Keyed by the asker's last message: writing again brings a dismissed item back.
    waiting = list(
        access.awaiting_reply(access.visible(ctx.tournament, ctx.staff))
        .annotate(last_in=Max("messages__pk", filter=Q(messages__kind=EnquiryMessage.Kind.INBOUND)))
        .order_by("pk")
        .values_list("pk", "last_in")
    )
    if not waiting:
        return None
    n = len(waiting)
    link = url("mail_enquiry_detail", pk=waiting[0][0]) if n == 1 else url("mail_enquiries")
    return _item(
        ctx,
        "questions",
        title=f"{n} question{'s wait' if n != 1 else ' waits'} for a reply",
        hint="Answer them under Enquiries.",
        url=link,
        covers=(f"question:{pk}:{last_in}" for pk, last_in in waiting),
    )


def _notices(ctx: TodoContext, user, url: _Urls, groups) -> TodoItem | None:
    notices = list(
        open_rejection_notices(ctx.tournament)
        .select_related("person__join_link")
        .prefetch_related("person__join_link__roles")
    )
    share_leagues((notice.person for notice in notices), ctx.tournament)
    theirs = [
        notice
        for notice in notices
        if approver_sides(user, ctx.tournament, ctx.staff, notice.person, groups=groups)
    ]
    if not theirs:
        return None
    n = len(theirs)
    if url.lists and n > 1:
        link = url("applications_declined")
    else:
        link = url("application_rejection", pk=theirs[0].person_id)
    return _item(
        ctx,
        "notices",
        title=f"{n} rejection notice{'s' if n != 1 else ''} not sent",
        # The skip view keeps a skipped notice open: it stays here until it is sent.
        hint="Send the e-mail to each vetoed applicant. A skipped one stays here until it is sent.",
        url=link,
        covers=(f"notice:{notice.pk}" for notice in theirs),
    )
