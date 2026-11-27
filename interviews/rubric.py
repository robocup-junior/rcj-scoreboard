"""The rubric of an interview: the documents rubric engine on interview rows."""

from documents.rubric import sync_rubric
from interviews.models import InterviewBlock, InterviewQuestion


def sync_interview_rubric(interview, payload) -> None:
    """Diff-sync a rubric tree (validated with
    ``documents.rubric.validate_review_blocks_payload``) onto ``interview``'s blocks and
    questions. Scores of a removed question stay in ``InterviewScore.scores`` but no longer
    count, as the score reads only the rubric's questions."""
    sync_rubric(
        interview,
        payload,
        block_model=InterviewBlock,
        question_model=InterviewQuestion,
        owner_field="interview",
    )
