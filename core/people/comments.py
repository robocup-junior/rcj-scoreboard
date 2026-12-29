"""Comments on an application (issue #686, shape 9): who reads one, who writes one, and the
mail to the earlier commenters.

Only the application's approvers read and write (``core.people.approvers.viewer_rights``): a
volunteer who decides as a peer does neither. A shared comment is for every approver; a
comment for one side is for that side's approvers and the organizers, and exists only in
international mode.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch, prefetch_related_objects
from django.utils.translation import gettext as _

from core.mail.volunteer_texts import Purpose, queue, volunteer_mail
from core.people.approval_models import ApprovalMode, PersonComment
from core.people.approvers import Viewer, viewer_rights
from core.scopes import staff_snapshot

Visibility = PersonComment.Visibility


def can_see(comment, viewer: Viewer) -> bool:
    """Whether ``viewer`` may read ``comment``."""
    return bool(viewer.sides) and (
        comment.visibility == Visibility.SHARED
        or viewer.organizer
        or comment.visibility in viewer.sides
    )


def load_comments(people) -> None:
    """Fetch the comments of all ``people``, oldest first with their authors, in one query:
    :func:`visible_comments` then reads them without one of its own."""
    prefetch_related_objects(
        people,
        Prefetch(
            "comments",
            queryset=PersonComment.objects.select_related("author").order_by("created_at", "id"),
        ),
    )


def visible_comments(person, viewer: Viewer) -> list[PersonComment]:
    """The comments on ``person``'s application that ``viewer`` may read, oldest first."""
    if not viewer.sides:
        return []
    load_comments([person])  # nothing to do when a list loaded them already
    return [comment for comment in person.comments.all() if can_see(comment, viewer)]


def comment_choices(viewer: Viewer, tournament) -> list[tuple[str, str]]:
    """What ``viewer`` may post a comment as: nothing for someone who is no approver; else
    shared, and in international mode each side they approve."""
    if not viewer.sides:
        return []
    values = [Visibility.SHARED.value]
    if tournament.approval_mode == ApprovalMode.INTERNATIONAL:
        values += sorted(viewer.sides)
    return [(value, Visibility(value).label) for value in values]


def add_comment(person, author, staff, body: str, visibility: str) -> PersonComment:
    """Post ``body`` on ``person``'s application as ``author`` (``staff``: their snapshot), for
    ``visibility`` to read. ``PermissionDenied`` for someone who does not approve this
    application, and for a side they do not approve or a side at all in regular mode. Each
    earlier commenter who may read it gets ``new_comment``, queued."""
    tournament = person.tournament
    viewer = viewer_rights(author, tournament, staff, person)
    if visibility not in dict(comment_choices(viewer, tournament)):
        if not viewer.sides:
            raise PermissionDenied(_("Only the approvers of an application may comment on it."))
        if tournament.approval_mode != ApprovalMode.INTERNATIONAL:
            raise PermissionDenied(_("Comments are shared with all approvers here."))
        raise PermissionDenied(_("You do not approve for that side."))
    comment = PersonComment.objects.create(
        person=person, author=author, body=body, visibility=visibility
    )
    _notify_earlier(comment)
    return comment


def _notify_earlier(comment) -> None:
    """Queue one ``new_comment`` to each earlier commenter who may read ``comment``: not its
    author, and nobody who has stopped approving this application since."""
    person = comment.person
    tournament = person.tournament
    commenters = {
        row.author_id: row.author
        for row in person.comments.exclude(pk=comment.pk)
        .exclude(author=None)
        .exclude(author=comment.author_id)
        .filter(author__is_active=True)
        .select_related("author")
    }
    for user in commenters.values():
        viewer = viewer_rights(user, tournament, staff_snapshot(user, tournament), person)
        if can_see(comment, viewer):
            queue(
                volunteer_mail(
                    tournament,
                    Purpose.NEW_COMMENT,
                    reader=user,
                    applicant=person,
                    dedupe_key=f"comment:{comment.pk}:{user.pk}",
                )
            )
