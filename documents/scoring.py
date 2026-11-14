"""Document scores: what a league's reviewed documents give each team.

A document's score comes from its submitted reviews (``compute_document_scores``); a league's
document score is the weighted sum of its counting documents' normalized scores
(``league_document_score``). Each counting document (``counts_toward_ranking``, on, scored)
has a ``ranking_weight`` in percent and the weights of a league add up to 100. A league with
exactly one counting document needs no weight: it is 100. How much the document score is worth
in the league's ranking is the sport's own setting (Rescue: its 20% of the stage ranking,
Soccer: "documents are worth N points").
"""

from collections import defaultdict
from decimal import Decimal

from django.db.models import prefetch_related_objects

from documents.coverage import counting_reviews_qs
from documents.models import MINIMUM_REVIEWER, Document

#: How far the weights may be from 100 (they are typed with two decimals).
TOLERANCE = Decimal("0.01")


def counting_documents(league, documents=None) -> list[Document]:
    """The documents of ``league`` that feed its ranking: on, scored and counting. ``documents``:
    the league's documents when the caller already has them (saves the query)."""
    if documents is None:
        documents = Document.objects.on().filter(league=league)
    return [
        d
        for d in sorted(documents, key=lambda d: (d.order, d.pk))
        if d.is_on and d.counts_toward_ranking and not d.is_unscored
    ]


def _weights_of(counting) -> dict[int, Decimal]:
    if len(counting) == 1:
        return {counting[0].pk: Decimal(100)}
    return {
        d.pk: d.ranking_weight if d.ranking_weight is not None else Decimal(0) for d in counting
    }


def effective_weights(league, counting=None) -> dict[int, Decimal]:
    """``{document pk: weight in percent}`` of the league's counting documents: a lone one is
    100, a missing weight counts 0. ``counting``: ``counting_documents(league)`` when the caller
    already has it."""
    return _weights_of(counting_documents(league) if counting is None else counting)


def weights_text(total) -> str:
    """The confirmation of weights that add up: ``Weights: 100% ✓``."""
    return f"Weights: {total.normalize():f}% \u2713"


def check_weights(total) -> str:
    """The problem with weights adding up to ``total`` ("" when they add up to 100)."""
    if abs(total - 100) > TOLERANCE:
        return f"Weights add up to {total.normalize():f}%, must be 100%."
    return ""


def weight_problems(league, counting=None) -> list[str]:
    """What is wrong with the weights of ``league`` (empty: nothing). Several counting documents
    each need a weight and the weights add up to 100. ``counting``: as for ``effective_weights``."""
    if counting is None:
        counting = counting_documents(league)
    if not counting:
        return []
    problems = []
    if len(counting) > 1:
        problems += [f"{d.name} has no weight." for d in counting if d.ranking_weight is None]
    if message := check_weights(sum(_weights_of(counting).values(), Decimal(0))):
        problems.append(message)
    return problems


def normalized_percent(document: Document, entry: dict) -> Decimal:
    """One team's score of ``document`` on a 0-100 scale. Normalized documents score 0-1 against
    the league's best (1 is 100%); absolute ones are a share of their maximum points."""
    if document.score_mode == Document.ScoreMode.ABSOLUTE:
        maximum = entry["max_points"]
        return entry["score"] / maximum * 100 if maximum else Decimal(0)
    return entry["score"] * 100


def league_document_score(league, documents=None, scores=None) -> dict[int, Decimal]:
    """``{team_id: 0-100}``: sum of weight/100 x normalized score over the counting documents. A
    team without a score for a document gets 0 for it. ``documents`` (``counting_documents``)
    and ``scores`` (``{document pk: compute_document_scores(document)}``) when the caller
    already has them."""
    if documents is None:
        documents = counting_documents(league)
    weights = effective_weights(league, documents)
    total = {pk: Decimal(0) for pk in league.teams.values_list("pk", flat=True)}
    for document in documents:
        entries = scores[document.pk] if scores else compute_document_scores(document)
        for team_id, entry in entries.items():
            total[team_id] += weights[document.pk] / 100 * normalized_percent(document, entry)
    return total


def _submitted_reviews(document):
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


def _penalty_multiplier(submission):
    penalty = Decimal(submission.penalty_percent) if submission else Decimal(0)
    return (Decimal(100) - penalty) / Decimal(100)


def is_scored(value) -> bool:
    """Whether a review's score for a question is filled in (0 is a score)."""
    return value is not None and value != ""


def _question_ratings(reviews, question):
    qid = str(question.id)
    return [
        Decimal(str(review.scores[qid])) for review in reviews if is_scored(review.scores.get(qid))
    ]


def compute_document_scores(document):
    """Compute every team's score for one document in one pass: submitted reviews of
    currently authorized reviewers only, an Olympic-trimmed mean per question from
    ``MINIMUM_REVIEWER`` reviewers on (a plain average below), summed per block,
    penalty-adjusted (``Submission.penalty_percent``), normalized against the league's
    per-block maximum, and averaged by block weight (a weighted average, 0..1).

    League-wide by necessity: the per-block normalization divides by the MAX raw score across
    the whole league, so one team's score cannot be computed in isolation.

    ``score_mode="absolute"`` scores each team on its own, see :func:`_compute_absolute_scores`.

    Returns ``{team_id: {"score": Decimal, "reviewed": bool}}`` (absolute mode adds
    ``"max_points"``) with an entry for every team of the league; ``reviewed`` is whether the
    team has a submitted review."""
    if document.score_mode == Document.ScoreMode.ABSOLUTE:
        return _compute_absolute_scores(document)
    teams = list(document.league.teams.all())
    reviewed = _submitted_reviews(document)

    def entry(team_id, score):
        return {"score": score, "reviewed": bool(reviewed.get(team_id, (None, []))[1])}

    zero_result = {team.id: entry(team.id, Decimal(0)) for team in teams}
    blocks = []
    for block in document.review_blocks.prefetch_related("questions"):
        questions = list(block.questions.all())
        if block.weight != 0 and questions:
            blocks.append((block, questions))
    if not teams or not blocks:
        return zero_result

    raw_by_team = {}
    for team in teams:
        submission, reviews = reviewed.get(team.id, (None, []))
        multiplier = _penalty_multiplier(submission)
        raw_by_team[team.id] = {
            block.id: sum(
                (_question_average(_question_ratings(reviews, q)) for q in questions),
                Decimal(0),
            )
            * multiplier
            for block, questions in blocks
        }

    max_by_block = {
        block.id: max((raw_by_team[t.id][block.id] for t in teams), default=Decimal(0))
        for block, _questions in blocks
    }
    total_weight = sum((block.weight for block, _questions in blocks), Decimal(0))
    result = {}
    for team in teams:
        total = Decimal(0)
        for block, _questions in blocks:
            max_score = max_by_block[block.id]
            normalized = (raw_by_team[team.id][block.id] / max_score) if max_score else Decimal(0)
            total += normalized * block.weight
        average = total / total_weight
        result[team.id] = entry(team.id, min(max(average, Decimal(0)), Decimal(1)))
    return result


def _question_average(ratings):
    """One question's score: the plain average, or the average without the single highest and
    lowest rating from ``MINIMUM_REVIEWER`` reviewers on (an Olympic trim)."""
    n = len(ratings)
    if n >= MINIMUM_REVIEWER:
        return (sum(ratings) - min(ratings) - max(ratings)) / Decimal(n - 2)
    if n:
        return sum(ratings) / Decimal(n)
    return Decimal(0)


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


def _rubric_questions(document) -> list:
    """The document's rubric questions in order. Reads the blocks and their questions in at most
    two queries (none when the caller prefetched ``review_blocks__questions``)."""
    blocks = list(document.review_blocks.all())
    prefetch_related_objects(blocks, "questions")
    return [q for block in blocks for q in block.questions.all()]


def document_max_points(document) -> Decimal:
    """The most the document can give: the sum of its rubric questions' tops (0 with no rubric).
    Derived on every read, never stored."""
    return sum((question_top(q) for q in _rubric_questions(document)), Decimal(0))


def _compute_absolute_scores(document):
    """Absolute points, with no comparison between teams.

    Per question the reviewers' level points are averaged (trimmed from five reviewers on).
    The points are the sum of each question's average level points, out of the sum of the
    questions' highest levels; the total is reduced by the team's penalty percent (a late
    hand-in's, or the host's). Drafts and reviews by people without a reviewer row do not count.

    Returns ``{team_id: {"score": Decimal, "reviewed": bool, "max_points": Decimal}}`` with an
    entry for every team of the league.
    """
    questions = _rubric_questions(document)
    max_points = sum((question_top(q) for q in questions), Decimal(0))
    reviewed = _submitted_reviews(document)

    result = {}
    for team in document.league.teams.all():
        submission, reviews = reviewed.get(team.id, (None, []))
        earned = sum(
            (
                min(_question_average(_question_ratings(reviews, q)), question_top(q))
                for q in questions
            ),
            Decimal(0),
        )
        score = min(earned, max_points) * _penalty_multiplier(submission)
        result[team.id] = {
            "score": score.quantize(Decimal("0.01")),
            "reviewed": bool(reviews),
            "max_points": max_points,
        }
    return result
