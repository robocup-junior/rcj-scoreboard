"""Document scores: what a league's reviewed documents give each team.

The rubric helpers of a document and an interview (levels, the most a question gives, the
document's maximum) and the reviews that count. How the judges' scores combine into a document's
points is its scoring graph (``documents.graphs.rubric``); how the counting documents
(``counts_toward_ranking``, on, scored) count in a ranking is the Overall graph of the league
(``documents.graphs.overall``).
"""

from collections import defaultdict
from decimal import Decimal

from django.db.models import prefetch_related_objects

from documents.coverage import counting_reviews_qs
from documents.models import Document


def counting_documents(league, documents=None) -> list[Document]:
    """The documents of ``league`` that feed its ranking: on, scored and counting. ``documents``:
    the league's documents when the caller already has them (saves the query)."""
    if documents is None:
        documents = (
            Document.objects.on().filter(league=league).prefetch_related("review_blocks__questions")
        )
    return [
        d
        for d in sorted(documents, key=lambda d: (d.order, d.pk))
        if d.is_on and d.counts_toward_ranking and not d.is_unscored
    ]


def submitted_reviews(document):
    """``{team_id: (submission, [review, ...])}`` of the teams that handed ``document`` in: its
    counting reviews (``coverage.counting_reviews_qs``)."""
    submissions = {s.team_id: s for s in document.submissions.filter(submitted_at__isnull=False)}
    reviews = defaultdict(list)
    if submissions:
        for review in counting_reviews_qs(submission__document=document):
            reviews[review.submission_id].append(review)
    return {
        team_id: (submission, reviews.get(submission.pk, []))
        for team_id, submission in submissions.items()
    }


def is_scored(value) -> bool:
    """Whether a review's score for a question is filled in (0 is a score)."""
    return value is not None and value != ""


def level_ranges(levels) -> list[tuple[int, int, dict]]:
    """``(first, last, level)`` per rubric level, low to high. A level covers its ``points`` up
    to its ``to``; with no ``to`` it covers up to the point before the next level (its own
    points for the last), so a level rubric 0/1/3/5 offers 0, 1-2, 3-4 and 5."""
    ordered = sorted(levels or [], key=lambda level: level["points"])
    out = []
    for index, level in enumerate(ordered):
        first = int(level["points"])
        if level.get("to") is not None:
            last = int(level["to"])
        elif index + 1 < len(ordered):
            last = int(ordered[index + 1]["points"]) - 1
        else:
            last = first
        out.append((first, last, level))
    return out


def _get(question, key):
    return question.get(key) if isinstance(question, dict) else getattr(question, key)


def allowed_scores(question) -> list[int]:
    """Every whole number a reviewer may give ``question``: the numbers of its level ranges,
    else its scale."""
    ranges = level_ranges(_get(question, "levels"))
    if ranges:
        return sorted({n for first, last, _level in ranges for n in range(first, last + 1)})
    return list(range(_get(question, "scale_least"), _get(question, "scale_most") + 1))


def question_top(question) -> Decimal:
    """The most a rubric question can give: the end of its highest level range, else the end of
    its scale. Works on a ``ReviewQuestion`` and on a payload dict."""
    ranges = level_ranges(_get(question, "levels"))
    if ranges:
        return Decimal(max(last for _first, last, _level in ranges))
    return Decimal(str(_get(question, "scale_most") or 0))


def payload_max_points(payload) -> Decimal:
    """The maximum of a rubric tree (the payload of ``sync_review_blocks``): every question's top."""
    return sum(
        (question_top(q) for block in payload or [] for q in block.get("questions") or []),
        Decimal(0),
    )


def rubric_blocks(document) -> list:
    """The rubric blocks of a document or an interview with their questions, in order. Reads them
    in at most two queries (none when the caller prefetched ``review_blocks__questions``)."""
    blocks = list(document.review_blocks.all())
    prefetch_related_objects(blocks, "questions")
    return blocks


def rubric_questions(document) -> list:
    """The questions of ``rubric_blocks``, in order."""
    return [q for block in rubric_blocks(document) for q in block.questions.all()]


def document_max_points(document) -> Decimal:
    """The most the document can give: the sum of its rubric questions' tops (0 with no rubric).
    Derived on every read, never stored."""
    return sum((question_top(q) for q in rubric_questions(document)), Decimal(0))
