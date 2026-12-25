"""Documents, reviews, and Cabinet: the sport-neutral models.

A document belongs to one league; a team hands it in (``Submission``, one per team and
document) and reviewers score it (``Review``). Views and helpers live in the sibling modules.
Submodules group the tables by concern; import from here."""

from core.activity.audit import audit_register
from core.activity.tags import ACCESS, Tags
from documents.models.blocks import (
    DEFAULT_MAX_FILE_MB,
    DOCUMENT_QUESTION_TYPES,
    QUESTION_ID_MAX_LENGTH,
    UPLOAD_PATH_QUESTION_ID_CHARS,
    validate_blocks_shape,
)
from documents.models.cabinet import CabinetFile, cabinet_file_path
from documents.models.document import (
    Document,
    DocumentQuerySet,
    DocumentSettings,
    DocumentType,
    RankingSettings,
    items_for_team,
)
from documents.models.review import (
    MAX_REVIEW_COUNT,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewOffer,
    ReviewQuestion,
    drop_reviewer_rows,
    move_reviewer_rows,
    reviewer_league_ids,
    sync_reviewer_rows,
)
from documents.models.scoring_graph import ScoringGraph
from documents.models.submission import (
    Submission,
    SubmissionFile,
    SubmissionImage,
    SubmissionVersion,
    _generate_answer_image_key,
    newest_version_prefetch,
    submission_file_path,
    submission_image_path,
)

# Team documents and their review: the answers are logged in full (the old text must stay
# available); the Activity page shows long values collapsed.
audit_register(Document, CabinetFile, DocumentSettings)
audit_register(SubmissionFile, Review, tournament="submission__team__league__tournament")
audit_register(RankingSettings, tournament="league__tournament")
audit_register(Reviewer, tournament="league__tournament", tags=Tags(ACCESS))
audit_register(ReviewBlock, tournament="document__league__tournament")
audit_register(ReviewQuestion, tournament="review_block__document__league__tournament")
audit_register(
    ReviewAssignment,
    tournament="review_block__document__league__tournament",
    tags=Tags(ACCESS),
)
audit_register(
    ReviewOffer, tournament="document__tournament", tags=Tags(leagues=("document__league_id",))
)
# Tournament copies are logged; the site library rows (tournament NULL) belong to no tournament.
audit_register(ScoringGraph, DocumentType, unscoped_rows=True)
# The per-question revision stamps change on every autosave; the answers themselves are logged.
audit_register(Submission, tournament="team__league__tournament", exclude=["answer_revisions"])
