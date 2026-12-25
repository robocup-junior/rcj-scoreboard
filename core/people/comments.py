"""Comments on an application: who reads one, who writes one, and the
mail to the earlier commenters.

Only the application's approvers read and write (``core.people.approvers.Approver.sides``): a
volunteer who decides as a peer does neither. A shared comment is for every approver; a
comment for one side is for that side's approvers and the organizers, and exists only in
international mode.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch, prefetch_related_objects

from core.mail.volunteer_texts import Purpose, address, queue, volunteer_mail
from core.people.approval_models import ApprovalMode, PersonComment
from core.people.approvers import Approver

Visibility = PersonComment.Visibility


def _can_see(comment, approver, sides) -> bool:
    """Whether ``approver``, who approves the application for ``sides``, may read ``comment``."""
    return bool(sides) and (
        comment.visibility == Visibility.SHARED or approver.organizer or comment.visibility in sides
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


def visible_comments(approver, person) -> list[PersonComment]:
    """The comments on ``person``'s application that ``approver`` may read, oldest first."""
    sides = approver.sides(person)
    if not sides:
        return []
    load_comments([person])  # nothing to do when a list loaded them already
    return [comment for comment in person.comments.all() if _can_see(comment, approver, sides)]


def comment_choices(approver, person) -> list[tuple[str, str]]:
    """What ``approver`` may post a comment on ``person``'s application as: nothing for someone
    who is no approver of it; else shared, and in international mode each side they approve."""
    sides = approver.sides(person)
    if not sides:
        return []
    values = [Visibility.SHARED.value]
    if approver.tournament.approval_mode == ApprovalMode.INTERNATIONAL:
        values += sorted(sides)
    return [(value, Visibility(value).label) for value in values]


def add_comment(approver, person, body: str, visibility: str) -> PersonComment:
    """Post ``body`` on ``person``'s application as ``approver``, for ``visibility`` to read.
    ``PermissionDenied`` for someone who does not approve this application, and for a side they
    do not approve or a side at all in regular mode. Each earlier commenter who may read it gets
    ``new_comment``, queued."""
    if visibility not in dict(comment_choices(approver, person)):
        if not approver.sides(person):
            raise PermissionDenied("Only the approvers of an application may comment on it.")
        if approver.tournament.approval_mode != ApprovalMode.INTERNATIONAL:
            raise PermissionDenied("Comments are shared with all approvers here.")
        raise PermissionDenied("You do not approve for that side.")
    comment = PersonComment.objects.create(
        person=person, author=approver.user, body=body, visibility=visibility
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
        reader = Approver(user, tournament)
        if _can_see(comment, reader, reader.sides(person)):
            queue(
                volunteer_mail(
                    tournament,
                    Purpose.NEW_COMMENT,
                    to=address(user),
                    applicant=person,
                    dedupe_key=f"comment:{comment.pk}:{user.pk}",
                )
            )
