"""The reviewer's to-do list: one row per team that handed in a document the reviewer covers,
with their own progress on it. Pure reads, a fixed number of queries whatever the team count.

State of a row: ``submitted`` (the review is submitted and the team has not resubmitted since),
``changed`` (a review exists and the team's newest version is not the one it was made on; stays
until the reviewer submits again), ``in_progress`` (a score or a comment), else ``not_started``.
A review that predates version tracking (no ``reviewed_version``) is never ``changed``.

Teams left off: never submitted, conflicted (unless a host confirmed the reviewer for the team),
declared as a conflict by the reviewer, or not covered by the reviewer's assignments."""

from collections import defaultdict
from dataclasses import dataclass

from django.urls import reverse

from documents.conflicts import conflict_reasons
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    Reviewer,
    ReviewQuestion,
    Submission,
    SubmissionVersion,
)
from documents.scoring import is_scored

NOT_STARTED, IN_PROGRESS, SUBMITTED, CHANGED = "not_started", "in_progress", "submitted", "changed"


@dataclass
class ReviewRow:
    team: object
    submission: Submission
    review: Review | None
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


def _has_text(comments) -> bool:
    return any(str(text).strip() for text in (comments or {}).values())


def review_state(review, newest_version_id, scored) -> str:
    """The state of ``review`` (None: no row yet) against the team's newest version, with
    ``scored`` questions scored: the one rule My reviews, Status and the Open view share."""
    if review is None:
        return NOT_STARTED
    if review.reviewed_version_id not in (None, newest_version_id):
        return CHANGED
    if review.submitted_at:
        return SUBMITTED
    if scored or _has_text(review.comments):
        return IN_PROGRESS
    return NOT_STARTED


def review_path(page, tournament, league, *, pk, **extra):
    """URL of a review page (``team``, ``file``) of the document ``pk``."""
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, "pk": pk, **extra}
    return reverse(f"documents:review_{page}", kwargs=kwargs)


def _cards(user, documents) -> list[ReviewCard]:
    documents = list(documents)
    if not documents or not user.is_authenticated:
        return []
    by_id = {d.pk: d for d in documents}

    # {document: {block id: [question id]}}
    questions = defaultdict(lambda: defaultdict(list))
    for question_id, block_id, document_id in ReviewQuestion.objects.filter(
        review_block__document__in=documents
    ).values_list("pk", "review_block_id", "review_block__document_id"):
        questions[document_id][block_id].append(str(question_id))

    # The document's assignments, this reviewer's: only assigned reviewers cover a document.
    mine = defaultdict(list)  # document id -> [(block id, team id | None, conflict confirmed)]
    for document_id, block_id, team_id, confirmed in ReviewAssignment.objects.filter(
        review_block__document__in=documents, reviewer__user=user
    ).values_list(
        "review_block__document_id",
        "review_block_id",
        "team_id",
        "conflict_confirmed",
    ):
        mine[document_id].append((block_id, team_id, confirmed))

    def blocks_for(document_id, team_id):
        return {b for b, t, _ in mine[document_id] if t is None or t == team_id}

    def assigned_anywhere(document_id):
        return {b for b, _, _ in mine[document_id]}

    live = [d for d in documents if questions[d.pk] and bool(assigned_anywhere(d.pk))]
    submissions = list(
        Submission.objects.filter(document__in=live).select_related("team").order_by("team__name")
    )
    newest = {}  # submission id -> (version id, late)
    for submission_id, version_id, late in SubmissionVersion.objects.filter(
        submission__document__in=live
    ).values_list("submission_id", "pk", "late"):
        # Meta ordering is newest first: the first row per submission wins.
        newest.setdefault(submission_id, (version_id, late))
    reviews = {
        r.submission_id: r
        for r in Review.objects.filter(submission__document__in=live, reviewer=user)
    }
    confirmed_teams = {
        (document_id, team_id)
        for document_id, rows in mine.items()
        for _, team_id, confirmed in rows
        if confirmed and team_id is not None
    }
    conflicts = {}  # league id -> {team id: reasons}
    for league_id, league in {d.league_id: d.league for d in live}.items():
        teams = [s.team for s in submissions if s.team.league_id == league_id]
        conflicts[league_id] = conflict_reasons(user, league, teams)

    rows_by_document = defaultdict(list)
    for submission in submissions:
        if submission.pk not in newest:
            continue
        document = by_id[submission.document_id]
        team = submission.team
        if (
            conflicts[document.league_id].get(team.pk)
            and (document.pk, team.pk) not in confirmed_teams
        ):
            continue
        review = reviews.get(submission.pk)
        if review is not None and review.conflict_declared_at:
            continue
        allowed = blocks_for(document.pk, team.pk)
        if not allowed:
            continue
        question_ids = [
            q
            for block_id, ids in questions[document.pk].items()
            if block_id in allowed
            for q in ids
        ]
        scores = review.scores if review else {}
        scored = sum(1 for q in question_ids if is_scored(scores.get(q)))
        version_id, late = newest[submission.pk]
        state = review_state(review, version_id, scored)
        rows_by_document[document.pk].append(
            ReviewRow(
                team=team,
                submission=submission,
                review=review,
                state=state,
                scored=scored,
                total=len(question_ids),
                late=late,
                url=review_path(
                    "team", document.tournament, document.league, pk=document.pk, team_pk=team.pk
                ),
            )
        )
    return [
        ReviewCard(
            league=d.league,
            document=d,
            rows=rows_by_document[d.pk],
            done=sum(1 for r in rows_by_document[d.pk] if r.state == SUBMITTED),
            total=len(rows_by_document[d.pk]),
        )
        for d in live
    ]


def review_cards(user, tournament) -> list[ReviewCard]:
    """One card per document of the leagues ``user`` holds a ``Reviewer`` row for in
    ``tournament``, in league order, document order, team name."""
    if not user.is_authenticated:
        return []
    league_ids = Reviewer.objects.filter(user=user, league__tournament=tournament).values(
        "league_id"
    )
    documents = (
        Document.objects.on()
        .filter(league_id__in=league_ids)
        .select_related("league", "league__tournament", "tournament")
        .order_by("league__order", "league__name", "order", "id")
    )
    return _cards(user, documents)


def rows_for(user, config) -> list[ReviewRow]:
    """The rows of one document, by the same rules as ``review_cards``."""
    cards = _cards(user, [config])
    return cards[0].rows if cards else []


def todo_count(user, tournament) -> tuple[int, int]:
    """``(reviews to do, of which changed)``: rows not yet submitted."""
    rows = [row for card in review_cards(user, tournament) for row in card.rows]
    return (
        sum(1 for row in rows if row.state != SUBMITTED),
        sum(1 for row in rows if row.state == CHANGED),
    )


def next_unfinished(rows, after_team_id=None) -> ReviewRow | None:
    """The first row not yet submitted after the team ``after_team_id`` (wrapping to the start,
    never that team itself); the first one overall without ``after_team_id``."""
    position = next((i for i, r in enumerate(rows) if r.team.pk == after_team_id), -1)
    ordered = rows[position + 1 :] + rows[: max(position, 0)]
    return next((r for r in ordered if r.state != SUBMITTED), None)


def neighbours(rows, team_id) -> tuple[ReviewRow | None, ReviewRow | None]:
    """``(previous, next)`` in the list's order, ``None`` at either end (or for a team not in it)."""
    position = next((i for i, r in enumerate(rows) if r.team.pk == team_id), None)
    if position is None:
        return None, None
    before = rows[position - 1] if position > 0 else None
    after = rows[position + 1] if position + 1 < len(rows) else None
    return before, after
