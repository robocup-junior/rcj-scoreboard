"""Notes on an application (issue #686): who reads one, who writes one, and the mail to those
who wrote one before.

Everyone who can decide the application reads and writes them, and so does the LOC on every
application (``core.people.approvers.viewer_rights``). The volunteer never does. An older note
that was for one side of the former two-side approval stays with the organizers.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch, prefetch_related_objects

from core.mail.volunteer_texts import Purpose, queue, volunteer_mail
from core.people.approval_models import PersonComment
from core.people.approvers import Viewer, viewer_rights
from core.scopes import staff_snapshot

Visibility = PersonComment.Visibility


def can_see(comment, viewer: Viewer) -> bool:
    """Whether ``viewer`` may read ``comment``."""
    return viewer.reads and (comment.visibility == Visibility.SHARED or viewer.organizer)


def load_comments(people) -> None:
    """Fetch the notes of all ``people``, oldest first with their authors, in one query:
    :func:`visible_comments` then reads them without one of its own."""
    prefetch_related_objects(
        people,
        Prefetch(
            "comments",
            queryset=PersonComment.objects.select_related("author").order_by("created_at", "id"),
        ),
    )


def visible_comments(person, viewer: Viewer) -> list[PersonComment]:
    """The notes on ``person``'s application that ``viewer`` may read, oldest first."""
    if not viewer.reads:
        return []
    load_comments([person])  # nothing to do when a list loaded them already
    return [comment for comment in person.comments.all() if can_see(comment, viewer)]


def add_comment(person, author, staff, body: str) -> PersonComment:
    """Post ``body`` on ``person``'s application as ``author`` (``staff``: their snapshot).
    ``PermissionDenied`` for someone who does not read this application. Each earlier writer who
    may read it gets ``new_comment``, queued."""
    if not viewer_rights(author, person.tournament, staff, person).reads:
        raise PermissionDenied("Only those who decide an application may write notes on it.")
    comment = PersonComment.objects.create(person=person, author=author, body=body)
    _notify_earlier(comment)
    return comment


def _notify_earlier(comment) -> None:
    """Queue one ``new_comment`` to each earlier writer who may read ``comment``: not its
    author, and nobody who has stopped deciding this application since."""
    person = comment.person
    tournament = person.tournament
    writers = {
        row.author_id: row.author
        for row in person.comments.exclude(pk=comment.pk)
        .exclude(author=None)
        .exclude(author=comment.author_id)
        .filter(author__is_active=True)
        .select_related("author")
    }
    for user in writers.values():
        viewer = viewer_rights(user, tournament, staff_snapshot(user, tournament), person)
        if can_see(comment, viewer):
            queue(
                volunteer_mail(
                    tournament,
                    Purpose.NEW_COMMENT,
                    reader=user,
                    applicant=person,
                    page="tournament:applications",
                    dedupe_key=f"comment:{comment.pk}:{user.pk}",
                )
            )
