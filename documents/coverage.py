"""Who covers which team of a document, and which reviews count.

Only reviewers assigned to a team's hand-in cover it. ``Review.unassigned_at`` is kept equal to
"not covered" by ``sync_coverage``, so ``counting_reviews_qs`` is the one place that says whether
a review counts toward scores, the removal warnings and the staff role warnings."""

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from documents.models import Review, ReviewAssignment, Reviewer
from documents.review_changes import reopen_returned


def covers(pairs, user_id, team_id) -> bool:
    """Whether ``user_id`` is assigned to ``team_id``'s hand-in, given a document's ``pairs``
    (``{(reviewer user pk, team pk | None)}``; ``None``: every team)."""
    return (user_id, None) in pairs or (user_id, team_id) in pairs


def sync_coverage(config) -> None:
    """Keep ``Review.unassigned_at`` in step with the assignments of ``config``: a review of a
    reviewer who is not assigned to its team (only assigned reviewers cover a document) is marked
    (kept, not counted); one whose reviewer covers the team again is cleared and, if the team
    handed in a newer version meanwhile, reopened. Call after every change to the document's
    assignments."""
    pairs = set(
        ReviewAssignment.objects.filter(review_block__document=config).values_list(
            "reviewer__user_id", "team_id"
        )
    )
    now = timezone.now()
    returned = []
    with transaction.atomic():
        for review in (
            Review.objects.select_for_update()
            .filter(submission__document=config)
            .select_related("submission__document")
        ):
            covered = covers(pairs, review.reviewer_id, review.submission.team_id)
            if covered and review.unassigned_at is not None:
                review.unassigned_at = None
                returned.append(review)
            elif not covered and review.unassigned_at is None:
                review.unassigned_at = now
            else:
                continue
            review.save(update_fields=["unassigned_at", "updated_at"])
        reopen_returned(returned)


def counting_reviews_qs(**filters):
    """The reviews that count in scores: submitted, on a submitted hand-in, not declared as a
    conflict, still covered (``unassigned_at`` empty), by a reviewer who holds a ``Reviewer`` row
    of the league. ``filters`` narrow them further."""
    return Review.objects.filter(
        Exists(
            Reviewer.objects.filter(
                user_id=OuterRef("reviewer_id"),
                league_id=OuterRef("submission__document__league_id"),
            )
        ),
        submitted_at__isnull=False,
        conflict_declared_at__isnull=True,
        unassigned_at__isnull=True,
        submission__submitted_at__isnull=False,
        **filters,
    )


def counting_reviews(user, tournament, sport) -> int:
    """How many reviews by ``user`` count in the scores of ``sport``'s leagues in ``tournament``
    (revoking the sport's reviewer role drops all of them)."""
    return counting_reviews_qs(
        reviewer=user,
        submission__document__league__tournament=tournament,
        submission__document__league__league_type=sport,
    ).count()


def no_longer_count(n) -> str:
    """The warning before something drops ``n`` submitted reviews (empty for none)."""
    if not n:
        return ""
    return f"{n} submitted review{'s' if n != 1 else ''} will no longer count"


class RemovalPreview:
    """What removing a reviewer's assignments from one document would drop; reads the document's
    assignments and counting reviews once."""

    def __init__(self, config):
        self.rows = list(
            ReviewAssignment.objects.filter(review_block__document=config).values_list(
                "pk", "reviewer_id", "reviewer__user_id", "team_id"
            )
        )
        self.reviews = list(
            counting_reviews_qs(submission__document=config).values_list(
                "reviewer_id", "submission__team_id"
            )
        )

    def dropped(self, reviewer, team=None) -> int:
        """``team``: ``None`` every assignment of ``reviewer``, ``"all"`` their all-teams one,
        else a team (or its pk)."""
        team_id = getattr(team, "pk", team)
        gone = {
            pk
            for pk, reviewer_id, _user, assigned_team in self.rows
            if reviewer_id == reviewer.pk
            and (
                team is None
                or (team == "all" and assigned_team is None)
                or (team != "all" and assigned_team == team_id)
            )
        }
        pairs = {(user, t) for pk, _rid, user, t in self.rows if pk not in gone}
        return sum(
            1
            for user_id, review_team in self.reviews
            if user_id == reviewer.user_id and not covers(pairs, user_id, review_team)
        )


def dropped_by_removal(reviewer, config, team=None) -> int:
    """How many submitted, counting reviews by ``reviewer`` (a ``Reviewer``) of ``config`` stop
    counting when their assignment is removed: all of them (``team=None``), the all-teams one
    (``"all"``) or one team's."""
    return RemovalPreview(config).dropped(reviewer, team)
