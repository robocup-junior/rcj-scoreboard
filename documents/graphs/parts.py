"""The parts of a league's scoring graph and the numbers the graph's input nodes read.

A *part* is one source of scores: a run stage or Technical Challenge (Rescue), the gameplay place
(Soccer), a counting document, a counting interview. The providers here read what the old fixed
formulas read (the counting reviews and interview scores, the submission's penalty, the stage
values, the typed-in scores); the graph does the arithmetic.
"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction

from documents.scoring import (
    counting_documents,
    is_scored,
    question_top,
    rubric_questions,
    submitted_reviews,
)
from interviews.models import Interview
from interviews.status import counting_scores_qs

RUN, CHALLENGE, DOCUMENT, INTERVIEW, GAMEPLAY = (
    "run",
    "challenge",
    "document",
    "interview",
    "gameplay",
)
GAMEPLAY_KEY = "gameplay"
#: The node types that carry a part's key in ``settings.part``; a Score on its pages node has none,
#: it belongs to the one ``assessed`` node upstream of it.
ITEMS = ("assessed", "competition")


@dataclass(frozen=True)
class Part:
    key: str  # "stage:<pk>", "document:<pk>", "interview:<pk>" or "gameplay"
    label: str
    kind: str
    stage: object = None
    #: The Document or Interview of a document / interview part.
    item: object = None

    @property
    def judged(self) -> bool:
        """Whether the part is filled in by judges (a document or an interview)."""
        return self.kind in (DOCUMENT, INTERVIEW)


def counting_interviews(league, interviews=None) -> list[Interview]:
    """The league's interviews that feed the ranking: they count toward it and their rubric can
    give points. ``interviews``: every interview of the league, with ``review_blocks__questions``
    prefetched, when the caller already has them (saves the queries)."""
    if interviews is None:
        interviews = (
            Interview.objects.filter(league=league, counts_toward_ranking=True)
            .prefetch_related("review_blocks__questions")
            .order_by("pk")
        )
    else:
        interviews = sorted((i for i in interviews if i.counts_toward_ranking), key=lambda i: i.pk)
    return [
        interview
        for interview in interviews
        if sum((question_top(q) for q in rubric_questions(interview)), Decimal(0)) > 0
    ]


def parts_of(league, *, stages=None, documents=None, interviews=None) -> list[Part]:
    """The league's parts in display order: run stages and Technical Challenges (Rescue) or the
    gameplay place (anything else), the counting documents, the counting interviews.

    A caller that has read the rows of many leagues at once passes this league's: ``stages``
    (every stage, as ``rescue.ranking_stages.stages_of`` takes them), ``documents`` (every
    document, as ``counting_documents`` takes them: with ``review_blocks__questions``
    prefetched) and ``interviews`` (as ``counting_interviews`` takes them). Each one given saves
    its queries; the parts are the same."""
    if league.league_type == "rescue":
        from rescue.constants import RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
        from rescue.ranking_stages import stage_key, stages_of

        parts = [
            Part(
                stage_key(stage),
                stage.name,
                CHALLENGE if stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE else RUN,
                stage=stage,
            )
            for stage in stages_of(league, stages)
        ]
    else:
        parts = [Part(GAMEPLAY_KEY, "Gameplay", GAMEPLAY)]
    parts += [
        Part(f"document:{d.pk}", d.name or f"Document {d.pk}", DOCUMENT, item=d)
        for d in counting_documents(league, documents)
    ]
    parts += [
        Part(f"interview:{i.pk}", i.name, INTERVIEW, item=i)
        for i in counting_interviews(league, interviews)
    ]
    return parts


def question_rows(item, *, questions=None) -> list[dict]:
    """The rubric of a document or interview for an ``assessed`` node's ``questions`` setting:
    ``{key, label, top}`` per question, in rubric order. The key is the question's id."""
    if questions is None:
        questions = rubric_questions(item)
    return [{"key": str(q.pk), "label": q.title, "top": str(question_top(q))} for q in questions]


def _fraction(value) -> Fraction:
    return Fraction(str(value))


@dataclass
class JudgedInput:
    """What the judges gave one document or interview: the ``assessed`` value per team, and which
    teams have a counting review or score."""

    assessed: dict  # {team id: assessed run value}
    scored: set  # team ids with at least one counting review or interview score
    max_points: Decimal = Decimal(0)


def judged_input(part_or_item, team_ids, *, questions=None) -> JudgedInput:
    """The input of a document or interview (a ``Part`` or the item itself), read exactly as the
    old scores read it: the counting reviews of the teams that handed in, the counting interview
    scores. ``factor`` is the late-penalty factor ``(100 - percent) / 100`` of the team's
    submission (1 for an interview and for a team that did not hand in)."""
    item = getattr(part_or_item, "item", part_or_item)
    if questions is None:
        questions = rubric_questions(item)
    q_tops = [(q, question_top(q)) for q in questions]
    tops = {str(q.pk): _fraction(top) for q, top in q_tops}
    maximum = sum(tops.values(), Fraction(0))
    max_points = sum((top for _q, top in q_tops), Decimal(0))
    score_maps: dict = defaultdict(list)
    factors = {}
    if isinstance(item, Interview):
        for score in counting_scores_qs(item):
            score_maps[score.team_id].append(score.scores)
    else:
        for team_id, (submission, reviews) in submitted_reviews(item).items():
            score_maps[team_id] = [r.scores for r in reviews]
            factors[team_id] = Fraction(100 - submission.penalty_percent, 100)
    assessed = {
        team_id: {
            "factor": factors.get(team_id, Fraction(1)),
            "questions": [
                {
                    "key": qid,
                    "ratings": [
                        _fraction(s[qid])
                        for s in score_maps.get(team_id, [])
                        if is_scored(s.get(qid))
                    ],
                    "top": top,
                }
                for qid, top in tops.items()
            ],
            "max": maximum,
        }
        for team_id in team_ids
    }
    return JudgedInput(
        assessed, {team_id for team_id, maps in score_maps.items() if maps}, max_points
    )
