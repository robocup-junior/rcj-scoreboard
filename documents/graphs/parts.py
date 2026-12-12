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
from interviews.scoring import counting_scores_qs

RUN, CHALLENGE, DOCUMENT, INTERVIEW, GAMEPLAY = (
    "run",
    "challenge",
    "document",
    "interview",
    "gameplay",
)
GAMEPLAY_KEY = "gameplay"
#: The node types that carry a part's key in ``settings.part``.
CARRIERS = ("form", "penalty_percent", "part_score", "part")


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


def counting_interviews(league) -> list[Interview]:
    """The league's interviews that feed the ranking: they count toward it and their rubric can
    give points."""
    return [
        interview
        for interview in Interview.objects.filter(
            league=league, counts_toward_ranking=True
        ).order_by("pk")
        if sum((question_top(q) for q in rubric_questions(interview)), Decimal(0)) > 0
    ]


def parts_of(league) -> list[Part]:
    """The league's parts in display order: run stages and Technical Challenges (Rescue) or the
    gameplay place (anything else), the counting documents, the counting interviews."""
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
            for stage in stages_of(league)
        ]
    else:
        parts = [Part(GAMEPLAY_KEY, "Gameplay", GAMEPLAY)]
    parts += [
        Part(f"document:{d.pk}", d.name or f"Document {d.pk}", DOCUMENT, item=d)
        for d in counting_documents(league)
    ]
    parts += [
        Part(f"interview:{i.pk}", i.name, INTERVIEW, item=i) for i in counting_interviews(league)
    ]
    return parts


def question_rows(item) -> list[dict]:
    """The rubric of a document or interview for a ``form`` node's ``questions`` setting:
    ``{key, label, top}`` per question, in rubric order. The key is the question's id."""
    return [
        {"key": str(q.pk), "label": q.title, "top": str(question_top(q))}
        for q in rubric_questions(item)
    ]


def _fraction(value) -> Fraction:
    return Fraction(str(value))


@dataclass
class JudgedInput:
    """What the judges gave one document or interview: the ``form`` value and the penalty percent
    per team, and which teams have a counting review or score."""

    forms: dict  # {team id: form run value}
    percents: dict  # {team id: Fraction}
    scored: set  # team ids with at least one counting review or interview score


def judged_input(part_or_item, team_ids) -> JudgedInput:
    """The input of a document or interview (a ``Part`` or the item itself), read exactly as the
    old scores read it: the counting reviews of the teams that handed in, the counting interview
    scores; the penalty is the submission's."""
    item = getattr(part_or_item, "item", part_or_item)
    questions = rubric_questions(item)
    tops = {str(q.pk): _fraction(question_top(q)) for q in questions}
    maximum = sum(tops.values(), Fraction(0))
    score_maps: dict = defaultdict(list)
    percents = {}
    if isinstance(item, Interview):
        for score in counting_scores_qs(item):
            score_maps[score.team_id].append(score.scores)
    else:
        for team_id, (submission, reviews) in submitted_reviews(item).items():
            score_maps[team_id] = [r.scores for r in reviews]
            percents[team_id] = Fraction(submission.penalty_percent)
    forms = {
        team_id: {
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
    scored = {team_id for team_id, maps in score_maps.items() if maps}
    return JudgedInput(forms, {t: percents.get(t, Fraction(0)) for t in team_ids}, scored)
