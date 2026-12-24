"""Documents, reviews, and Cabinet: the sport-neutral models.

A document belongs to one league; a team hands it in (``Submission``, one per team and
document) and reviewers score it (``Review``). Views and helpers live in the sibling modules.
Submodules group the tables by concern; import from here."""

from core.activity.audit import audit_register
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

__all__ = [
    "DEFAULT_MAX_FILE_MB",
    "DOCUMENT_QUESTION_TYPES",
    "MAX_REVIEW_COUNT",
    "QUESTION_ID_MAX_LENGTH",
    "UPLOAD_PATH_QUESTION_ID_CHARS",
    "CabinetFile",
    "Document",
    "DocumentQuerySet",
    "DocumentSettings",
    "DocumentType",
    "RankingSettings",
    "Review",
    "ReviewAssignment",
    "ReviewBlock",
    "ReviewOffer",
    "ReviewQuestion",
    "Reviewer",
    "ScoringGraph",
    "Submission",
    "SubmissionFile",
    "SubmissionImage",
    "SubmissionVersion",
    "_generate_answer_image_key",
    "cabinet_file_path",
    "drop_reviewer_rows",
    "items_for_team",
    "move_reviewer_rows",
    "newest_version_prefetch",
    "reviewer_league_ids",
    "submission_file_path",
    "submission_image_path",
    "sync_reviewer_rows",
    "validate_blocks_shape",
]

for _model, _path in (
    # Team documents and their review: the answers are logged in full (the old text
    # must stay available); the Activity page shows long values collapsed.
    (Document, "tournament"),
    (SubmissionFile, "submission__team__league__tournament"),
    (Reviewer, "league__tournament"),
    (Review, "submission__team__league__tournament"),
    (ReviewBlock, "document__league__tournament"),
    (ReviewQuestion, "review_block__document__league__tournament"),
    (ReviewAssignment, "review_block__document__league__tournament"),
    (ReviewOffer, "document__tournament"),
    # Cabinet files are logged too (user, 2026-11-08).
    (CabinetFile, "tournament"),
    (DocumentSettings, "tournament"),
    (RankingSettings, "league__tournament"),
):
    audit_register(_model, tournament=_path)
# Tournament copies are logged; the site library rows (tournament NULL) belong to no tournament.
audit_register(ScoringGraph, tournament="tournament", unscoped_rows=True)
# The tournament's copies of the document types are logged too (Shape 40); the site library rows
# (tournament NULL) are not.
audit_register(DocumentType, tournament="tournament", unscoped_rows=True)
# The per-question revision stamps change on every autosave; the answers themselves are logged.
audit_register(
    Submission, tournament="team__league__tournament", exclude_fields=["answer_revisions"]
)
