"""How far reviewers are: each reviewer's progress on a team's hand-in (``ReviewIndex``,
``reviewer_progress``), and the reviewer's own to-do list of one row per team that handed in a
document they cover. Pure reads, a fixed number of queries whatever the team count.

The states are those of ``Review.state``, and ``SKIPPED``: a conflict of interest no host
confirmed leaves the team out of the reviewer's work, as a conflict they declared does.

Teams left off the to-do list: never submitted, conflicted (unless a host confirmed the reviewer
for the team), declared as a conflict by the reviewer, or not covered by their assignments."""

from collections import defaultdict
from dataclasses import dataclass, field

from django.db.models import Exists, OuterRef
from django.urls import reverse

from documents.conflicts import conflicts_of_users
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    ReviewQuestion,
    Submission,
    SubmissionVersion,
)
from documents.models.judging import CHANGED, CONFLICT_DECLARED, SUBMITTED
from documents.scoring import is_scored

SKIPPED = "skipped"


@dataclass
class ReviewerProgress:
    """How far one reviewer is on one team's document, and any conflict."""

    reviewer: object  # the core.User
    review: Review  # an unsaved one before their first save
    #: A state of ``Review.state``, or ``SKIPPED``.
    state: str
    #: Of the questions the reviewer is asked.
    answered: int
    total: int
    #: Why they have a conflict of interest with the team (empty: none), and whether a host
    #: confirmed them all the same.
    conflict: str = ""
    conflict_confirmed: bool = False
    #: Organizer-only: ``[(section title or "Overall", text)]`` in rubric order, empty ones omitted.
    comments: list[tuple[str, str]] = field(default_factory=list)

    @property
    def expected(self) -> bool:
        """Whether the reviewer is meant to review this team."""
        return self.state not in (SKIPPED, CONFLICT_DECLARED)

    @property
    def missing(self) -> bool:
        return self.expected and self.state != SUBMITTED

    @property
    def reopen_requested(self) -> bool:
        return self.state == SUBMITTED and self.review.reopen_requested_at is not None


def reviewer_progress(
    reviewer, review, questions, newest_version_id, *, conflict="", confirmed=False, comments=()
) -> ReviewerProgress:
    """The progress of ``reviewer`` with their ``review`` (None: not begun) of the rubric
    ``questions`` they are asked, against the team's newest version."""
    review = review or Review()
    answered = sum(is_scored(review.scores.get(str(q.pk))) for q in questions)
    state = review.state(answered, newest_version_id)
    if conflict and not confirmed and state != CONFLICT_DECLARED:
        state = SKIPPED
    return ReviewerProgress(
        reviewer=reviewer,
        review=review,
        state=state,
        answered=answered,
        total=len(questions),
        conflict=conflict,
        conflict_confirmed=bool(conflict) and confirmed,
        comments=list(comments),
    )


class ReviewIndex:
    """Who reviews which of ``teams`` in the ``documents`` of ``tournament``, and how far they
    are. ``reviewer`` (a user) reads only theirs."""

    def __init__(self, tournament, documents, teams, *, reviewer=None):
        reviews = Review.objects.filter(submission__document__in=documents)
        assignments = ReviewAssignment.objects.filter(
            review_block__document__in=documents
        ).select_related("review_block", "reviewer__user")
        if reviewer is not None:
            reviews = reviews.filter(reviewer=reviewer)
            assignments = assignments.filter(reviewer__user=reviewer)
        self.reviews = {(r.submission_id, r.reviewer_id): r for r in reviews}
        #: {document pk: its rubric sections, in order}
        self.blocks = defaultdict(list)
        for block in ReviewBlock.objects.filter(document__in=documents).prefetch_related(
            "questions"
        ):
            self.blocks[block.document_id].append(block)
        #: {(document pk, team pk or None for every team): {user: {section pk}}}
        self.assigned = defaultdict(lambda: defaultdict(set))
        #: {(document pk, team pk, user pk)} of the conflicts a host confirmed
        self.confirmed = set()
        for a in assignments:
            document_id, user = a.review_block.document_id, a.reviewer.user
            self.assigned[document_id, a.team_id][user].add(a.review_block_id)
            if a.conflict_confirmed:
                self.confirmed.add((document_id, a.team_id, user.pk))
        users = {user for reviewers in self.assigned.values() for user in reviewers}
        self.conflicts = conflicts_of_users(users, tournament, teams)

    def progress(self, document, team, submission, newest_version_id) -> list[ReviewerProgress]:
        """The reviewers assigned to ``team``'s hand-in of ``document`` (``submission``, None
        without one), by email."""
        blocks_of = defaultdict(set)
        for scope in (None, team.pk):
            for user, block_ids in self.assigned.get((document.pk, scope), {}).items():
                blocks_of[user] |= block_ids
        out = []
        for user, block_ids in sorted(blocks_of.items(), key=lambda kv: kv[0].email):
            review = self.reviews.get((submission.pk, user.pk)) if submission else None
            blocks = self.blocks[document.pk]
            out.append(
                reviewer_progress(
                    user,
                    review,
                    [q for b in blocks if b.pk in block_ids for q in b.questions.all()],
                    newest_version_id,
                    conflict="; ".join(self.conflicts[user.pk].get(team.pk, [])),
                    confirmed=(document.pk, team.pk, user.pk) in self.confirmed,
                    comments=_comments(review, blocks) if review else (),
                )
            )
        return out


def _comments(review, blocks) -> list[tuple[str, str]]:
    titled = [(block.title, str(block.pk)) for block in blocks] + [("Overall", "overall")]
    return [
        (title, text) for title, key in titled if (text := review.comments.get(key, "")).strip()
    ]


# ---------------------------------------------------------------------------
# The reviewer's own list
# ---------------------------------------------------------------------------


@dataclass
class ReviewRow:
    team: object
    submission: Submission
    review: Review
    state: str
    scored: int
    total: int
    late: bool
    url: str


@dataclass
class ReviewCard:
    league: object
    document: Document
    rows: list[ReviewRow]
    done: int
    total: int

    @property
    def next_row(self) -> ReviewRow | None:
        return next_unfinished(self.rows)


def review_path(page, tournament, league, *, pk, **extra):
    """URL of a review page (``team``, ``file``) of the document ``pk``."""
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, "pk": pk, **extra}
    return reverse(f"documents:review_{page}", kwargs=kwargs)


def _cards(user, tournament, documents) -> list[ReviewCard]:
    """A card per document of ``documents`` that has rubric questions and ``user`` as a reviewer."""
    documents = list(
        documents.filter(
            Exists(ReviewQuestion.objects.filter(review_block__document=OuterRef("pk"))),
            Exists(
                ReviewAssignment.objects.filter(
                    review_block__document=OuterRef("pk"), reviewer__user=user
                )
            ),
        ).select_related("league")
    )
    if not documents:
        return []
    newest = {}  # submission pk -> (version pk, late)
    for submission_id, version_id, late in SubmissionVersion.objects.filter(
        submission__document__in=documents
    ).values_list("submission_id", "pk", "late"):
        # Meta ordering is newest first: the first row per submission wins.
        newest.setdefault(submission_id, (version_id, late))
    submissions = defaultdict(list)
    for submission in (
        Submission.objects.filter(pk__in=newest).select_related("team").order_by("team__name")
    ):
        submissions[submission.document_id].append(submission)
    index = ReviewIndex(
        tournament,
        documents,
        {s.team for handed_in in submissions.values() for s in handed_in},
        reviewer=user,
    )
    cards = []
    for document in documents:
        rows = []
        for submission in submissions[document.pk]:
            team, (version_id, late) = submission.team, newest[submission.pk]
            rows += [
                ReviewRow(
                    team=team,
                    submission=submission,
                    review=mine.review,
                    state=mine.state,
                    scored=mine.answered,
                    total=mine.total,
                    late=late,
                    url=review_path(
                        "team", tournament, document.league, pk=document.pk, team_pk=team.pk
                    ),
                )
                for mine in index.progress(document, team, submission, version_id)
                if mine.expected
            ]
        done = sum(row.state == SUBMITTED for row in rows)
        cards.append(ReviewCard(document.league, document, rows, done, len(rows)))
    return cards


def review_cards(user, tournament) -> list[ReviewCard]:
    """One card per document of ``tournament`` that ``user`` reviews, in league order, document
    order, team name."""
    if not user.is_authenticated:
        return []
    documents = Document.objects.on().filter(tournament=tournament)
    return _cards(
        user, tournament, documents.order_by("league__order", "league__name", "order", "id")
    )


def rows_for(user, config) -> list[ReviewRow]:
    """The rows of one document, by the same rules as ``review_cards``."""
    cards = _cards(user, config.tournament, Document.objects.filter(pk=config.pk))
    return cards[0].rows if cards else []


def todo_count(user, tournament) -> tuple[int, int]:
    """``(reviews to do, of which changed)``: rows not yet submitted."""
    rows = [row for card in review_cards(user, tournament) for row in card.rows]
    return (
        sum(1 for row in rows if row.state != SUBMITTED),
        sum(1 for row in rows if row.state == CHANGED),
    )


def next_unfinished(rows, after_team_id=None):
    """The first row not yet submitted after the team ``after_team_id`` (wrapping to the start,
    never that team itself); the first one overall without ``after_team_id``. Reads the rows of
    interviews too."""
    position = next((i for i, r in enumerate(rows) if r.team.pk == after_team_id), -1)
    ordered = rows[position + 1 :] + rows[: max(position, 0)]
    return next((r for r in ordered if r.state != SUBMITTED), None)


def neighbours(rows, team_id) -> tuple:
    """``(previous, next)`` in the list's order, ``None`` at either end (or for a team not in it)."""
    position = next((i for i, r in enumerate(rows) if r.team.pk == team_id), None)
    if position is None:
        return None, None
    before = rows[position - 1] if position > 0 else None
    after = rows[position + 1] if position + 1 < len(rows) else None
    return before, after
