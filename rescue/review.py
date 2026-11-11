"""Document review configuration (rubric blocks/questions), block-level
reviewer assignment (optionally team-scoped, optionally
coupled to the existing ``soccer.Referee`` model), CSV bulk-assignment,
per-reviewer completion status + reminder emails, and the reviewer-
facing queue/scoring form + Olympic-trimmed-mean score computation.

Source CMS surface: ``documents.leagues[].review[]`` (a real per-league
array of rubric blocks, each with its own ``questions[]`` -- see
``rcj-rescue-cms-1/views/document/review_editor.pug``), reviewer/team
assignment (``assignedReviewers`` on each review block, optionally
scoped to specific teams), and the CSV-import + reminder-email tooling
on the reviewer roster screen. This is a genuinely SEPARATE structure
from ``rescue.documents.DocumentConfig.blocks`` (the team-facing
submission form) -- reviewers score against the rubric defined here,
not against the submission's own question tree.

**CORRECTION**: an earlier implementation (``RescueDocumentBlockReviewer``,
since removed) wrongly assigned reviewers directly to the submission
form's own ``blocks[]`` JSON entries, conflating two independent
concerns the source keeps apart. This module -- and the migration plan's
"CORRECTION" note dated 2026-07-12 -- is the fix: reviewer assignment now
targets a block/question structure authored here, on
``RescueReviewConfigView``, not the submission builder's blocks.

``DocumentReviewer`` (the roster grant) and ``DocumentReview``
(one reviewer's submitted scores for one team) stay defined in
``rescue.documents`` -- they are the *account* half of review ("can this
user review at all"), unrelated to where the rubric/scoring structure
physically lives; moving them here would just add an import edge for no
benefit. Everything *about the rubric itself* (blocks, questions,
block-level assignment, scoring) lives in this module instead.
"""

import csv
import io
import json
import secrets
from collections import defaultdict
from contextvars import ContextVar
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.audit import audit_context
from core.csv_import import ParsedImport, decode_upload
from core.mail_models import OutboundEmail
from core.mail_views import send_outbound_email
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    RoleRequiredMixin,
    TournamentScopedMixin,
)
from core.models import League
from core.richtext import sanitize_host_html
from core.roles import Cap
from rescue.conflicts import conflict_reasons
from rescue.documents import (
    MINIMUM_REVIEWER,
    DocumentConfig,
    DocumentFile,
    DocumentReview,
    DocumentReviewer,
    TeamDocument,
    _builder_can_load,
    _render_blocks,
    document_config_for,
    get_or_create_document_config,
    render_version_blocks,
)
from rescue.portal import get_or_create_team_profile

#: The item the current review request is about: ``"document"`` for Rescue's one document, or
#: the pk of a soccer hand-in item. The review views are mounted twice (Rescue's
#: ``rescue:document_review_*``; soccer's ``materials:review_*``, one set per item) and read it
#: through :func:`_document_blocks` and its siblings, so one set of views serves every item. Set
#: per request by :class:`MaterialKindMixin`.
_KIND: ContextVar = ContextVar("review_material_item", default="document")


def current_kind():
    """``"document"`` (Rescue) or the current soccer item's pk."""
    return _KIND.get()


def _is_document() -> bool:
    return current_kind() == DocumentConfig.Kind.DOCUMENT


def config_filter(prefix="config") -> dict:
    """ORM filter selecting the current item's config through ``prefix`` (``config`` for a
    block or submission, ``review_block__config`` for an assignment)."""
    if _is_document():
        return {f"{prefix}__kind": DocumentConfig.Kind.DOCUMENT}
    return {f"{prefix}__pk": current_kind()}


class MaterialKindMixin:
    """Put first among a review view's bases: the ``item`` URL kwarg (default ``document``)
    is the item every helper below reads while the request runs."""

    def dispatch(self, request, *args, **kwargs):
        token = _KIND.set(kwargs.get("item", DocumentConfig.Kind.DOCUMENT))
        try:
            return super().dispatch(request, *args, **kwargs)
        finally:
            _KIND.reset(token)


def _require_review_league(league):
    """Rescue leagues review their ``document``; soccer leagues review a hand-in item."""
    if _is_document() != (league.league_type == League.Type.RESCUE):
        raise Http404
    if (
        not _is_document()
        and not DocumentConfig.objects.filter(
            league=league, pk=current_kind(), kind=DocumentConfig.Kind.ITEM
        ).exists()
    ):
        raise Http404
    return league


def review_path(page, tournament, league, *, item=None, **extra):
    """URL of a review page (``config``, ``assignments``, ``status``, ``queue``, ``team``,
    ``file``) of ``item`` (default: the current request's item)."""
    item = item or current_kind()
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, **extra}
    if item == DocumentConfig.Kind.DOCUMENT:
        return reverse(f"rescue:document_review_{page}", kwargs=kwargs)
    return reverse(f"materials:review_{page}", kwargs={**kwargs, "item": item})


def _current_config(league):
    """The league's config of the current item. Rescue's ``document`` is created on first
    use as always; a soccer item must already exist."""
    if _is_document():
        return get_or_create_document_config(league, kind=DocumentConfig.Kind.DOCUMENT)
    config = DocumentConfig.objects.filter(
        league=league, pk=current_kind(), kind=DocumentConfig.Kind.ITEM
    ).first()
    if config is None:
        raise Http404
    return config


def _document_blocks(league):
    """The rubric blocks of the league's current material (Rescue: its ``document``)."""
    return ReviewBlock.objects.filter(league=league, **config_filter())


def _league_documents(league):
    """The league's submissions of the current material (see :func:`_document_blocks`)."""
    return TeamDocument.objects.filter(profile__team__league=league, **config_filter())


def _material_assignments(league):
    """The current material's reviewer assignments in ``league``."""
    return ReviewAssignment.objects.filter(
        review_block__league=league, **config_filter("review_block__config")
    )


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class ReviewBlock(models.Model):
    """A scorable rubric section within one league's review configuration.

    ``client_key`` is a UUID minted once by the browser-side builder
    (``static/js/rescue_review_builder.js``) and never regenerated -- it
    is the stable identity ``sync_review_blocks`` diffs the posted tree
    against on every save (this feature reuses the "single big POST, JS
    builder" UX from ``rescue_document_builder.js``, but persists into
    real relational rows rather than a JSONField, since block/question
    identity here is referenced by ``ReviewAssignment`` and joined
    against for scoring -- the migration plan's JSON-vs-column rule:
    "promote to real columns when ... permission-checked ... or
    aggregated"). A real Django PK would not exist yet for a block the
    user just added client-side, so it cannot be the identity the client
    round-trips."""

    league = models.ForeignKey(
        "core.League", on_delete=models.CASCADE, related_name="rescue_review_blocks"
    )
    #: The material this rubric section belongs to (Rescue: the league's ``document`` config).
    #: ``league`` stays for the existing lookups; ``clean()`` keeps the two in step.
    config = models.ForeignKey(
        DocumentConfig, on_delete=models.CASCADE, related_name="review_blocks"
    )
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    weight = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=1,
        help_text="0 excludes this block from scoring entirely.",
    )
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["config", "client_key"], name="rescuereviewblock_one_per_key"
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.league})"

    def clean(self):
        super().clean()
        if self.config_id and self.league_id and self.config.league_id != self.league_id:
            raise ValidationError({"config": "The material must belong to the block's league."})


class ReviewQuestion(models.Model):
    """One scale rubric question (default 1-6, host-configurable bounds)
    within a :class:`ReviewBlock`. ``description`` is the rubric
    text a reviewer reads before voting -- host-authored, sanitized like
    Mail compose bodies (``core.richtext.sanitize_host_html``), NOT the
    team-authored ``sanitize_answer_html`` used for submission answers
    (different trust level, see that module's docstring)."""

    review_block = models.ForeignKey(
        ReviewBlock, on_delete=models.CASCADE, related_name="questions"
    )
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True, default="")
    scale_least = models.IntegerField(default=1)
    scale_most = models.IntegerField(default=6)
    required = models.BooleanField(default=True)
    #: Rubric levels for the soccer 0/1/3/5 picker: ``[{"label": ..., "points": ...}]``.
    #: ``None`` keeps the integer scale (Rescue).
    levels = models.JSONField(null=True, blank=True)
    #: A bonus item (extra points on top of the rubric, for example open-sourcing files).
    bonus = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "client_key"], name="rescuereviewquestion_one_per_key"
            ),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if (
            self.scale_least is not None
            and self.scale_most is not None
            and self.scale_least >= self.scale_most
        ):
            raise ValidationError({"scale_most": "scale_most must be greater than scale_least."})


class ReviewAssignment(models.Model):
    """Grants one already-granted :class:`~rescue.documents.DocumentReviewer`
    the right to score one :class:`ReviewBlock` -- optionally
    narrowed to a single ``team`` (a judging panel covering only certain
    teams); ``team=None`` means "every team in the league" (the common
    case). Several reviewers may share a block and one reviewer may
    cover several blocks -- M2M through this table, not a 1:1 grant.

    Two partial-unique constraints (mirroring ``soccer.Referee``'s
    ``referee_one_account_per_tournament`` pattern) rather than one plain
    ``UniqueConstraint`` on all three fields: a plain constraint would
    let ``team=NULL`` rows collide invisibly on every database that
    treats NULL as distinct (SQLite, PostgreSQL), silently allowing
    duplicate "all teams" grants for the same (block, reviewer)."""

    review_block = models.ForeignKey(
        ReviewBlock, on_delete=models.CASCADE, related_name="assignments"
    )
    reviewer = models.ForeignKey(
        DocumentReviewer, on_delete=models.CASCADE, related_name="block_assignments"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    #: A host named this reviewer for a team they have a conflict of interest with, and
    #: confirmed it (the confirmation is in the activity log).
    conflict_confirmed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["review_block", "reviewer", "team"],
                condition=models.Q(team__isnull=False),
                name="rescuereviewassignment_one_per_reviewer_block_team",
            ),
            models.UniqueConstraint(
                fields=["review_block", "reviewer"],
                condition=models.Q(team__isnull=True),
                name="rescuereviewassignment_one_per_reviewer_block_all_teams",
            ),
        ]

    def __str__(self):
        scope = f" ({self.team})" if self.team_id else " (all teams)"
        return f"{self.reviewer} on block {self.review_block_id}{scope}"

    def clean(self):
        super().clean()
        if (
            self.team_id
            and self.review_block_id
            and self.team.league_id != self.review_block.league_id
        ):
            raise ValidationError({"team": "Team must belong to the review block's league."})
        if (
            self.reviewer_id
            and self.review_block_id
            and self.reviewer.league_id != self.review_block.league_id
        ):
            raise ValidationError(
                {"reviewer": "Reviewer must be granted for the same league as this block."}
            )


# ---------------------------------------------------------------------------
# Review config builder: validate + diff-sync a posted block/question tree
# ---------------------------------------------------------------------------


def _is_whole_number(value) -> bool:
    """An int, or a finite float with no fractional part (``json.loads`` also yields NaN)."""
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def validate_review_blocks_payload(blocks):
    """Validate the shape of a posted review-block JSON tree (the
    ``rescue_review_builder.js`` POST contract) before
    ``sync_review_blocks`` touches the database. Returns a list of
    human-readable error strings (empty = valid)."""
    errors = []
    if not isinstance(blocks, list):
        return ["blocks must be a JSON array."]

    seen_block_keys = set()
    for i, block in enumerate(blocks):
        prefix = f"Block {i + 1}"
        if not isinstance(block, dict):
            errors.append(f"{prefix}: must be a JSON object.")
            continue

        client_key = block.get("client_key")
        if not client_key or not isinstance(client_key, str):
            errors.append(f"{prefix}: missing or invalid 'client_key'.")
        elif client_key in seen_block_keys:
            errors.append(f"{prefix}: duplicate client_key '{client_key}'.")
        else:
            seen_block_keys.add(client_key)

        if not block.get("title") or not isinstance(block.get("title"), str):
            errors.append(f"{prefix}: missing or invalid 'title'.")

        weight = block.get("weight")
        if weight is not None and (
            isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0
        ):
            errors.append(f"{prefix}: 'weight' must be a non-negative number if set.")

        questions = block.get("questions")
        if not isinstance(questions, list):
            errors.append(f"{prefix}: 'questions' must be a JSON array.")
            questions = []

        seen_question_keys = set()
        for j, question in enumerate(questions):
            qprefix = f"{prefix}, question {j + 1}"
            if not isinstance(question, dict):
                errors.append(f"{qprefix}: must be a JSON object.")
                continue

            qkey = question.get("client_key")
            if not qkey or not isinstance(qkey, str):
                errors.append(f"{qprefix}: missing or invalid 'client_key'.")
            elif qkey in seen_question_keys:
                errors.append(f"{qprefix}: duplicate client_key '{qkey}'.")
            else:
                seen_question_keys.add(qkey)

            if not question.get("title") or not isinstance(question.get("title"), str):
                errors.append(f"{qprefix}: missing or invalid 'title'.")

            least, most = question.get("scale_least"), question.get("scale_most")
            if (
                isinstance(least, bool)
                or isinstance(most, bool)
                or not isinstance(least, int)
                or not isinstance(most, int)
                or least >= most
            ):
                errors.append(
                    f"{qprefix}: 'scale_least'/'scale_most' must be integers with least < most."
                )

            levels = question.get("levels")
            if levels is not None:
                if not isinstance(levels, list) or not all(
                    isinstance(level, dict)
                    and isinstance(level.get("label"), str)
                    and not isinstance(level.get("points"), bool)
                    and isinstance(level.get("points"), (int, float))
                    for level in levels
                ):
                    errors.append(
                        f"{qprefix}: 'levels' must be a list of {{label, points}} objects."
                    )
                elif not all(level["label"].strip() for level in levels):
                    errors.append(f"{qprefix}: every level needs a label.")
                elif not all(_is_whole_number(level["points"]) for level in levels):
                    # A reviewer's score is a whole number, so a level worth 0.5 could never
                    # be picked (V4-10).
                    errors.append(f"{qprefix}: the points of a level must be whole numbers.")
                elif len({level["points"] for level in levels}) != len(levels):
                    errors.append(f"{qprefix}: two levels give the same points.")
            if "bonus" in question and not isinstance(question["bonus"], bool):
                errors.append(f"{qprefix}: 'bonus' must be true or false.")

    return errors


@transaction.atomic
def sync_review_blocks(league, payload, config=None):
    """Diff-sync a posted, already-validated block/question tree onto
    :class:`ReviewBlock`/:class:`ReviewQuestion` rows for
    ``league``, keyed by client-minted ``client_key``: create missing,
    update existing, delete anything no longer present. Cascades
    (``ReviewAssignment`` rows for a removed block) via the FK's
    ``on_delete=CASCADE``.

    Caller MUST validate with :func:`validate_review_blocks_payload`
    first -- this function assumes well-shaped input. ``config`` is the material the rubric
    belongs to (default: the league's Rescue ``document`` config, created if missing)."""
    config = config or _current_config(league)
    existing_blocks = {b.client_key: b for b in config.review_blocks.all()}
    seen_block_keys = set()

    for order, block in enumerate(payload):
        key = block["client_key"]
        seen_block_keys.add(key)
        title = block["title"]
        weight = Decimal(str(block["weight"] if block.get("weight") is not None else 1))
        row = existing_blocks.get(key)
        if row is None:
            row = ReviewBlock.objects.create(
                league=league,
                config=config,
                client_key=key,
                title=title,
                weight=weight,
                order=order,
            )
        else:
            row.title, row.weight, row.order = title, weight, order
            row.save(update_fields=["title", "weight", "order"])

        existing_questions = {q.client_key: q for q in row.questions.all()}
        seen_question_keys = set()
        for qorder, question in enumerate(block.get("questions", [])):
            qkey = question["client_key"]
            seen_question_keys.add(qkey)
            fields = {
                "title": question["title"],
                "description": sanitize_host_html(question.get("description") or ""),
                "scale_least": int(question["scale_least"]),
                "scale_most": int(question["scale_most"]),
                "required": bool(question.get("required", True)),
                "order": qorder,
            }
            # The Rescue builder posts neither: leave a rubric's levels and bonus flags alone.
            if "levels" in question:
                fields["levels"] = question["levels"] or None
            if "bonus" in question:
                fields["bonus"] = bool(question["bonus"])
            qrow = existing_questions.get(qkey)
            if qrow is None:
                ReviewQuestion.objects.create(review_block=row, client_key=qkey, **fields)
            else:
                for field_name, value in fields.items():
                    setattr(qrow, field_name, value)
                qrow.save(update_fields=list(fields))
        row.questions.exclude(client_key__in=seen_question_keys).delete()

    config.review_blocks.exclude(client_key__in=seen_block_keys).delete()


# ---------------------------------------------------------------------------
# Host: review config builder
# ---------------------------------------------------------------------------


class RescueReviewConfigView(
    MaterialKindMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    """League-scoped host builder for this league's review blocks +
    rubric questions -- INDEPENDENT of ``rescue.documents.
    RescueDocumentConfigView`` (the team-facing submission form builder).
    See :class:`ReviewBlock`'s docstring for why these are two
    separate structures.

    Same visual add/remove/reorder builder pattern as
    ``rescue_document_builder.js``, posting one whole-tree JSON payload
    that :func:`sync_review_blocks` diffs against the existing rows."""

    required_caps = Cap.DOCS_CONFIGURE

    template_name = "rescue/document_review_config.html"

    def get(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        return render(request, self.template_name, self._context(league))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        raw = request.POST.get("blocks_json") or ""
        if not raw.strip():
            # No payload at all (the builder script did not run): not "remove every block",
            # which would also delete their reviewer assignments (V4-13).
            ctx = self._context(
                league,
                errors=[
                    "Nothing was sent for the rubric, so nothing was changed. Reload the page."
                ],
            )
            return render(request, self.template_name, ctx, status=400)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            return self._failed_save(request, league, [f"Invalid JSON: {exc}"], raw, None)

        errors = validate_review_blocks_payload(payload)
        if errors:
            return self._failed_save(request, league, errors, raw, payload)

        sync_review_blocks(league, payload)
        messages.success(request, "Review configuration saved.")
        return redirect(review_path("config", self.tournament, league))

    def _failed_save(self, request, league, errors, raw, payload):
        """Re-render with what the host submitted, not the saved rows.

        Same rules as ``RescueDocumentConfigView._context``: the builder
        seeds from the submitted blocks when it can load them; otherwise,
        or when the save came from the raw editor (whose extra keys the
        builder would drop), the text reopens in the raw JSON editor and
        the builder keeps the saved blocks so saving it never writes ``[]``.
        """
        ctx = self._context(league, errors=errors)
        if request.POST.get("blocks_editor") != "json" and _builder_can_load(payload):
            ctx["seed"] = payload
        else:
            ctx["raw_blocks_json"] = raw
        return render(request, self.template_name, ctx, status=400)

    def _context(self, league, errors=None):
        blocks = _document_blocks(league).prefetch_related("questions")
        seed = [
            {
                "client_key": block.client_key,
                "title": block.title,
                "weight": float(block.weight),
                "questions": [
                    {
                        "client_key": question.client_key,
                        "title": question.title,
                        "description": question.description,
                        "scale_least": question.scale_least,
                        "scale_most": question.scale_most,
                        "required": question.required,
                        "levels": question.levels,
                        "bonus": question.bonus,
                    }
                    for question in block.questions.all()
                ],
            }
            for block in blocks
        ]
        return {
            "tournament": self.tournament,
            "league": league,
            "seed": seed,
            "rubric_levels": league.league_type != League.Type.RESCUE,
            "errors": errors or [],
            "raw_blocks_json": None,
        }


# ---------------------------------------------------------------------------
# Host: block-level reviewer assignment (optionally team-scoped) + CSV import
# ---------------------------------------------------------------------------


class RescueReviewAssignmentView(
    MaterialKindMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    """League-scoped host screen assigning granted reviewers to specific
    review blocks -- the second, independent half of review setup (see
    :class:`RescueDocumentReviewerListView`'s docstring). One
    add-assignment row (block + reviewer + optional team) plus a table
    of existing assignments with a remove action; several reviewers may
    share a block (a judging panel) and one reviewer may cover several
    blocks. A CSV bulk-import (``ReviewerEmail``, ``BlockTitle``,
    ``TeamName`` -- ``TeamName`` optional, blank applies to every team)
    is a preview-then-confirm two-step, mirroring
    ``rescue.views.RescueScheduleView``'s CSV tab."""

    required_caps = Cap.DOCS_CONFIGURE

    template_name = "rescue/document_review_assignments.html"

    def _session_key(self, league):
        return f"rescue_review_assignment_import:{league.id}"

    def _redirect(self, league):
        return redirect(review_path("assignments", self.tournament, league))

    def get(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        return render(request, self.template_name, self._context(league))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        action = request.POST.get("action")
        if action == "add":
            return self._add(request, league)
        if action == "remove":
            return self._remove(request, league)
        if action == "csv_preview":
            return self._csv_preview(request, league)
        if action == "csv_execute":
            return self._csv_execute(request, league)
        raise Http404

    def _add(self, request, league):
        from rescue.forms import RescueReviewAssignmentForm

        form = RescueReviewAssignmentForm(request.POST, league=league)
        if not form.is_valid():
            messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
            return self._redirect(league)
        blocks = list(form.cleaned_data["review_block"])
        reviewers = list(form.cleaned_data["reviewer"])
        teams = list(form.cleaned_data["team"]) or [None]
        # Conflicts of interest first, for the whole batch: one unconfirmed pair stops it.
        confirmed_pairs = set()
        unconfirmed = []
        for reviewer in reviewers:
            real_teams = [t for t in teams if t is not None]
            found = _conflicts(reviewer.user, league, real_teams) if real_teams else {}
            for team in real_teams:
                reasons = found.get(team.pk, [])
                if not reasons:
                    continue
                if request.POST.get("confirm_conflict") == "1":
                    confirmed_pairs.add((reviewer.pk, team.pk))
                else:
                    unconfirmed.append(
                        f"{reviewer.user.email} has a conflict of interest with {team.name} "
                        f"({'; '.join(reasons)})"
                    )
        if unconfirmed:
            messages.warning(
                request,
                "; ".join(unconfirmed) + ". Tick the confirmation to assign them anyway.",
            )
            return self._redirect(league)
        created_count = existing = confirmations_added = 0
        for reviewer in reviewers:
            for team in teams:
                confirmed = team is not None and (reviewer.pk, team.pk) in confirmed_pairs
                # The confirmation is in the activity log with the assignment it allowed.
                with audit_context(
                    additional_data={"conflict_confirmed": {"reviewer": reviewer.user.email}}
                    if confirmed
                    else None
                ):
                    for block in blocks:
                        assignment, created = ReviewAssignment.objects.get_or_create(
                            review_block=block,
                            reviewer=reviewer,
                            team=team,
                            defaults={"conflict_confirmed": confirmed},
                        )
                        confirmation_added = (
                            confirmed and not created and not assignment.conflict_confirmed
                        )
                        if confirmation_added:
                            assignment.conflict_confirmed = True
                            assignment.save(update_fields=["conflict_confirmed"])
                            confirmations_added += 1
                        created_count += created
                        existing += not created
        if created_count == 1 and not existing:
            assignment = ReviewAssignment.objects.filter(
                review_block=blocks[0], reviewer=reviewers[0], team=teams[0]
            ).first()
            team = assignment.team
            messages.success(
                request,
                f'Assigned {assignment.reviewer.user.email} to "{assignment.review_block.title}"'
                + (f" for {team.name}." if team else " (all teams)."),
            )
        elif created_count:
            messages.success(request, f"Added {created_count} assignment(s).")
        if created_count and teams == [None]:
            for reviewer in reviewers:
                skipped = len(_conflicts(reviewer.user, league))
                if skipped:
                    messages.info(
                        request,
                        f"{skipped} team(s) are left out for {reviewer.user.email} because of "
                        "a conflict of interest.",
                    )
        if confirmations_added:
            messages.success(
                request,
                "Conflict confirmed for the existing assignment."
                if confirmations_added == 1
                else f"Conflicts confirmed for {confirmations_added} existing assignments.",
            )
        unchanged = existing - confirmations_added
        if unchanged == 1 and not created_count:
            messages.info(request, "That assignment already exists.")
        elif unchanged:
            messages.info(request, f"{unchanged} assignment(s) already existed.")
        return self._redirect(league)

    def _remove(self, request, league):
        _material_assignments(league).filter(pk=request.POST.get("assignment_pk")).delete()
        messages.success(request, "Assignment removed.")
        return self._redirect(league)

    def _csv_preview(self, request, league):
        from rescue.forms import RescueReviewAssignmentCsvImportForm

        form = RescueReviewAssignmentCsvImportForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Choose a CSV file.")
            return self._redirect(league)

        raw = decode_upload(request.FILES["file"])
        if isinstance(raw, ParsedImport):
            messages.error(request, " ".join(raw.file_errors))
            return self._redirect(league)
        reader = csv.DictReader(io.StringIO(raw))
        expected = {"ReviewerEmail", "BlockTitle"}
        if not expected.issubset(set(reader.fieldnames or [])):
            messages.error(
                request, "CSV must have columns: ReviewerEmail, BlockTitle, TeamName (optional)."
            )
            return self._redirect(league)

        blocks_by_title = {b.title.strip().lower(): b for b in _document_blocks(league)}
        reviewers_by_email = {
            r.user.email.lower(): r
            for r in DocumentReviewer.objects.filter(league=league).select_related("user")
        }
        teams_by_name = {t.name.strip().lower(): t for t in league.teams.all()}

        rows, errors = [], []
        for i, raw_row in enumerate(reader, start=2):
            email = (raw_row.get("ReviewerEmail") or "").strip()
            title = (raw_row.get("BlockTitle") or "").strip()
            team_name = (raw_row.get("TeamName") or "").strip()
            reviewer = reviewers_by_email.get(email.lower())
            block = blocks_by_title.get(title.lower())
            team = teams_by_name.get(team_name.lower()) if team_name else None
            if not reviewer:
                errors.append(f"Row {i}: no granted reviewer with email '{email}'.")
                continue
            if not block:
                errors.append(f"Row {i}: no review block titled '{title}'.")
                continue
            if team_name and not team:
                errors.append(f"Row {i}: no team named '{team_name}' in this league.")
                continue
            if team and _conflicts(reviewer.user, league, [team]).get(team.pk):
                errors.append(
                    f"Row {i}: {reviewer.user.email} has a conflict of interest with {team.name}; "
                    "assign them by hand and confirm it."
                )
                continue
            rows.append(
                {
                    "reviewer_id": reviewer.id,
                    "reviewer_email": reviewer.user.email,
                    "block_id": block.id,
                    "block_title": block.title,
                    "team_id": team.id if team else None,
                    "team_name": team.name if team else "All teams",
                }
            )

        if errors:
            extra = f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""
            messages.error(request, " ".join(errors[:5]) + extra)
            return self._redirect(league)
        if not rows:
            messages.warning(request, "No rows found in that CSV.")
            return self._redirect(league)

        request.session[self._session_key(league)] = rows
        messages.info(request, f"Previewing {len(rows)} assignment(s) below -- confirm to import.")
        return self._redirect(league)

    def _csv_execute(self, request, league):
        rows = request.session.pop(self._session_key(league), None)
        if not rows:
            messages.error(request, "Nothing to import -- upload a CSV first.")
            return self._redirect(league)
        created = 0
        with transaction.atomic():
            for row in rows:
                _assignment, was_created = ReviewAssignment.objects.get_or_create(
                    review_block_id=row["block_id"],
                    reviewer_id=row["reviewer_id"],
                    team_id=row["team_id"],
                )
                if was_created:
                    created += 1
        skipped = len(rows) - created
        messages.success(
            request,
            f"Imported {created} new assignment(s)."
            + (f" {skipped} already existed." if skipped else ""),
        )
        return self._redirect(league)

    def _context(self, league):
        from rescue.forms import RescueReviewAssignmentCsvImportForm, RescueReviewAssignmentForm

        assignments = list(
            _material_assignments(league)
            .select_related("review_block", "reviewer__user", "team")
            .order_by("review_block__order", "reviewer__user__email")
        )
        return {
            "tournament": self.tournament,
            "league": league,
            "material": not _is_document(),
            "blocks": list(_document_blocks(league)),
            "reviewers": list(
                DocumentReviewer.objects.filter(league=league).select_related("user")
            ),
            "assignments": assignments,
            "csv_preview": self.request.session.get(self._session_key(league)),
            "add_form": RescueReviewAssignmentForm(league=league),
            "csv_form": RescueReviewAssignmentCsvImportForm(),
        }


# ---------------------------------------------------------------------------
# Host: per-reviewer completion status + reminder emails
# ---------------------------------------------------------------------------


class RescueReviewStatusView(MaterialKindMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Per-reviewer completion status across every block/team they're
    assigned, with a per-reviewer "send reminder" action listing only
    their remaining (not-yet-submitted) assignments -- completed
    reviewers are left out of the reminder body entirely, and a reviewer
    with zero pending work has no reminder to send at all."""

    required_caps = Cap.DOCS_CONFIGURE

    template_name = "rescue/document_review_status.html"

    def get(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        return render(request, self.template_name, self._context(league))

    def post(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        reviewer = get_object_or_404(
            DocumentReviewer, pk=request.POST.get("reviewer_pk"), league=league
        )
        back = redirect(review_path("status", self.tournament, league))
        rows = self._pending_rows(league, reviewer)
        if not rows:
            messages.info(
                request, f"{reviewer.user.email} has no pending reviews -- nothing to remind about."
            )
            return back

        team_list = "\n".join(f"- {row['team'].name} ({row['block'].title})" for row in rows)
        subject = f"Reminder: {len(rows)} pending document review(s) for {league.name}"
        plain_body = (
            f"Hi {reviewer.user.email},\n\n"
            f"You have {len(rows)} pending document review(s) in {league.name}:\n\n"
            f"{team_list}\n\n"
            "Please complete them at your earliest convenience."
        )
        # Team names, block titles and the league name are typed by others: escape them.
        html_body = "<p>" + escape(plain_body).replace("\n", "<br>") + "</p>"

        outbound = OutboundEmail.objects.create(
            tournament=self.tournament,
            team=None,
            tracking_token=secrets.token_urlsafe(32),
            to_email=reviewer.user.email,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
        )
        outbound.record_event("queued")
        send_outbound_email(outbound)
        if outbound.status == OutboundEmail.Status.ERROR:
            messages.error(request, f"Failed to send reminder to {reviewer.user.email}.")
        else:
            messages.success(
                request, f"Sent reminder to {reviewer.user.email} ({len(rows)} pending)."
            )
        return back

    @staticmethod
    def _pending_rows(league, reviewer):
        """Every (team, block) ``reviewer`` is assigned to review in
        ``league`` that they have not yet submitted. A submitted
        ``DocumentReview`` covers every block assigned to that
        reviewer for that team at once (one row per document+reviewer),
        so "done" is all-or-nothing per team, not per block."""
        teams = list(league.teams.all())
        blocks = list(_document_blocks(league))
        assignments = list(_material_assignments(league).filter(reviewer=reviewer))
        if not assignments or not blocks:
            return []

        all_team_block_ids = {a.review_block_id for a in assignments if a.team_id is None}
        team_specific = defaultdict(set)
        for assignment in assignments:
            if assignment.team_id:
                team_specific[assignment.team_id].add(assignment.review_block_id)

        documents_by_team = {
            d.profile.team_id: d for d in _league_documents(league).select_related("profile")
        }
        done_team_ids = set()
        if documents_by_team:
            submitted = DocumentReview.objects.filter(
                document_id__in=[d.id for d in documents_by_team.values()],
                reviewer=reviewer.user,
                submitted_at__isnull=False,
            ).select_related("document__profile")
            done_team_ids = {review.document.profile.team_id for review in submitted}

        blocks_by_id = {b.id: b for b in blocks}
        conflicts = _conflicts(reviewer.user, league)
        confirmed_team_ids = {a.team_id for a in assignments if a.conflict_confirmed}
        rows = []
        for team in teams:
            if team.id in done_team_ids:
                continue
            if team.id in conflicts and team.id not in confirmed_team_ids:
                continue
            assigned_block_ids = all_team_block_ids | team_specific.get(team.id, set())
            for block_id in sorted(assigned_block_ids):
                rows.append({"team": team, "block": blocks_by_id[block_id]})
        return rows

    @staticmethod
    def _conflicted_reviews(league):
        """Submitted reviews whose reviewer has a conflict with the team now (V4-15). They keep
        counting in the score; this only makes them visible. A host's confirmed assignment
        lifts the conflict, as it does for new reviews. Rescue's ``document`` has no conflict
        rules, so it never lists anything."""
        documents = {
            d.pk: d.profile.team for d in _league_documents(league).select_related("profile__team")
        }
        if not documents:
            return []
        by_reviewer = defaultdict(dict)
        for review in DocumentReview.objects.filter(
            document_id__in=list(documents), submitted_at__isnull=False
        ).select_related("reviewer"):
            by_reviewer[review.reviewer].update(
                {documents[review.document_id].pk: documents[review.document_id]}
            )
        authorized = {r.user_id: r for r in DocumentReviewer.objects.filter(league=league)}
        flagged = []
        for user, teams in by_reviewer.items():
            if user.pk not in authorized:
                continue  # their reviews do not count at all
            conflicts = _conflicts(user, league, list(teams.values()))
            confirmed = set(
                _material_assignments(league)
                .filter(reviewer__user=user, conflict_confirmed=True)
                .values_list("team_id", flat=True)
            )
            for team_id, team in teams.items():
                if conflicts.get(team_id) and team_id not in confirmed:
                    flagged.append({"reviewer": user, "team": team, "reasons": conflicts[team_id]})
        flagged.sort(key=lambda f: (f["reviewer"].email, f["team"].name))
        return flagged

    def _context(self, league):
        reviewers = list(DocumentReviewer.objects.filter(league=league).select_related("user"))
        rows = []
        for reviewer in reviewers:
            has_assignments = _material_assignments(league).filter(reviewer=reviewer).exists()
            pending = self._pending_rows(league, reviewer)
            rows.append(
                {
                    "reviewer": reviewer,
                    "has_assignments": has_assignments,
                    "pending": pending,
                    "pending_count": len(pending),
                }
            )
        rows.sort(key=lambda row: row["reviewer"].user.email)
        return {
            "tournament": self.tournament,
            "league": league,
            "rows": rows,
            "conflicted_reviews": self._conflicted_reviews(league),
        }


class _ReviewerOrHostRequiredMixin(MaterialKindMixin, RoleRequiredMixin):
    """Allow staff who configure this league's documents, or a user granted
    ``DocumentReviewer`` for this league. Source: ``auth.
    authCompetitionRole(req.user, competitionId, "INTERVIEW")`` is checked
    standalone on the reviewer endpoints -- hosts and the rescue committee
    additionally always pass here via ``Cap.DOCS_CONFIGURE``.

    Must combine with ``LeagueScopedMixin`` ahead of this class in the
    bases list -- MRO resolves ``self.league`` from there
    regardless of position."""

    required_role = "hosts and document reviewers"

    def can_configure_docs(self) -> bool:
        """Whether the caller may configure this league's documents (sees every block)."""
        return Cap.DOCS_CONFIGURE in self.staff.caps(self.league)

    def has_required_role(self, user, tournament) -> bool:
        return bool(self.staff.caps(self.league) & {Cap.DOCS_CONFIGURE, Cap.DOCS_REVIEW})


# ---------------------------------------------------------------------------
# Reviewer: assigned-team queue + per-team scoring form
# ---------------------------------------------------------------------------


def _assigned_block_ids(user, league, team=None):
    """Block ids ``user`` is assigned to review in ``league``, via their
    ``DocumentReviewer`` grant.

    Returns ``None`` -- meaning "unrestricted, see every block" -- when
    this league has not adopted block-level assignment at all yet (zero
    ``ReviewAssignment`` rows exist for it): a granted reviewer in
    a league nobody has ever run through the Assignments screen keeps
    exactly the original whole-league behavior, so turning this feature
    on is opt-in per league.

    ``team=None`` (the queue's whole-league summary banner) returns
    every block this reviewer has ANY assignment for, any team scope
    included. Passing a specific ``team`` (the per-team scoring form)
    narrows to blocks assigned either for that exact team or granted for
    "all teams"."""
    if not user.is_authenticated:
        return set()
    qs = _material_assignments(league)
    if not qs.exists():
        return None
    qs = qs.filter(reviewer__user=user)
    if team is not None:
        qs = qs.filter(models.Q(team=team) | models.Q(team__isnull=True))
    return set(qs.values_list("review_block_id", flat=True))


def _conflicts(user, league, teams=None) -> dict[int, list[str]]:
    """Conflicts of interest of ``user`` with the league's teams for the current material.
    Rescue's ``document`` keeps its behaviour: no conflict rules apply to it."""
    if _is_document():
        return {}
    return conflict_reasons(user, league, teams)


def is_conflicted(user, league, team) -> list[str]:
    """Why ``user`` may not review ``team`` (empty: they may). A host's explicit, confirmed
    assignment of the reviewer to this team lifts the conflict (the confirmation is logged)."""
    reasons = _conflicts(user, league, [team]).get(team.pk, [])
    if (
        reasons
        and _material_assignments(league)
        .filter(reviewer__user=user, team=team, conflict_confirmed=True)
        .exists()
    ):
        return []
    return reasons


def _refuse_if_conflicted(user, league, team):
    if reasons := is_conflicted(user, league, team):
        raise PermissionDenied(
            "You have a conflict of interest with this team: " + "; ".join(reasons)
        )


def _covers_team(allowed_block_ids) -> bool:
    """Whether an ``_assigned_block_ids(user, league, team=team)`` result
    lets the reviewer see that team's submission: unrestricted (``None``)
    or at least one block assigned for that team / all teams."""
    return allowed_block_ids is None or bool(allowed_block_ids)


def _review_questions(league, allowed_block_ids=None):
    """Every ``ReviewQuestion`` in ``league``'s review blocks, each
    paired with its parent block -- optionally restricted to
    ``allowed_block_ids`` (see ``_assigned_block_ids``)."""
    blocks = _document_blocks(league).prefetch_related("questions")
    if allowed_block_ids is not None:
        blocks = blocks.filter(id__in=allowed_block_ids)
    return [
        {"question": question, "block": block}
        for block in blocks
        for question in block.questions.all()
    ]


def _with_has_files(documents):
    """Annotate ``has_files``: file questions are stored as
    ``DocumentFile`` rows, not in ``answers``, so an upload-only
    submission still counts as a submission in the review lists."""
    return documents.annotate(
        has_files=models.Exists(DocumentFile.objects.filter(document=models.OuterRef("pk")))
    )


class RescueDocumentReviewQueueView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, TemplateView):
    """Every team in the league with a document submission, plus this
    reviewer's own progress on each. Every reviewer sees every team's
    row (the ``DocumentReviewer`` grant is whole-league, not
    per-team); what differs per reviewer is *which questions* they're
    asked to score once they open a team -- see
    ``RescueDocumentReviewFormView``, filtered by
    ``ReviewAssignment``."""

    template_name = "rescue/document_review_queue.html"

    def get(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        documents = (
            _with_has_files(_league_documents(league))
            .select_related("profile__team")
            .order_by("profile__team__name")
        )
        my_reviews = {
            review.document_id: review
            for review in DocumentReview.objects.filter(
                document__profile__team__league=league, reviewer=request.user
            )
        }
        is_host = self.can_configure_docs()
        conflicts = _conflicts(request.user, league)
        if conflicts:
            confirmed_ids = set(
                _material_assignments(league)
                .filter(reviewer__user=request.user, conflict_confirmed=True)
                .values_list("team_id", flat=True)
            )
            conflicts = {
                pk: reasons for pk, reasons in conflicts.items() if pk not in confirmed_ids
            }
        rows = [
            {
                "team": document.profile.team,
                "document": document,
                "review": my_reviews.get(document.id),
                "conflict": conflicts.get(document.profile.team_id),
            }
            for document in documents
            # Confirmed team assignments lift conflicts, as they do on the scoring form.
            # Other conflicts are hidden from reviewers and marked for hosts.
            if is_host or document.profile.team_id not in conflicts
        ]
        assigned_ids = None if is_host else _assigned_block_ids(request.user, league)
        assigned_block_titles = (
            list(
                _document_blocks(league).filter(id__in=assigned_ids).values_list("title", flat=True)
            )
            if assigned_ids is not None
            else None
        )
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": league,
                "rows": rows,
                "is_host": is_host,
                "assigned_block_titles": assigned_block_titles,
            },
        )


def _covered_team_ids(user, league):
    """Ids of the teams ``user`` has at least one block to score for in
    ``league`` -- the whole-league counterpart of
    ``_covers_team(_assigned_block_ids(user, league, team=team))`` in one
    query. ``None`` means every team (no assignments in this league yet,
    or an "all teams" assignment for this reviewer)."""
    assignments = _material_assignments(league)
    if not assignments.exists():
        return None
    team_ids = set(assignments.filter(reviewer__user=user).values_list("team_id", flat=True))
    return None if None in team_ids else team_ids


class RescueMyReviewsView(TournamentScopedMixin, TemplateView):
    """The signed-in reviewer's document reviews across every Rescue league
    they hold a ``DocumentReviewer`` grant for in this tournament:
    each per-league queue merged into one page, restricted to the teams
    their block assignments cover, linking straight to the scoring form.

    Like "My matches", a user with nothing to list gets a 404 -- hosts
    included, since their entry point is the Documents hub. The
    grant counts as visibility on a private tournament, same as
    ``_ReviewerOrHostRequiredMixin``."""

    template_name = "rescue/my_reviews.html"

    def _grants(self, user):
        from core.models import League

        if not user.is_authenticated:
            return DocumentReviewer.objects.none()
        return DocumentReviewer.objects.filter(
            user=user,
            league__tournament=self.tournament,
            league__league_type=League.Type.RESCUE,
        ).select_related("league")

    def dispatch(self, request, *args, **kwargs):
        self.grants = list(self._grants(request.user))
        if not self.grants:
            self.ensure_visible(request)
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            raise Http404("You are not a document reviewer in this tournament.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        leagues = sorted((grant.league for grant in self.grants), key=lambda x: (x.order, x.name))
        my_reviews = {
            review.document_id: review
            for review in DocumentReview.objects.filter(
                reviewer=user, document__profile__team__league__in=leagues
            )
        }
        groups = []
        for league in leagues:
            team_ids = _covered_team_ids(user, league)
            documents = _with_has_files(_league_documents(league))
            if team_ids is not None:
                documents = documents.filter(profile__team_id__in=team_ids)
            rows = []
            for document in documents.select_related("profile__team").order_by(
                "profile__team__name"
            ):
                review = my_reviews.get(document.id)
                if review is None:
                    status = "not_started"
                elif review.submitted_at:
                    status = "submitted"
                else:
                    status = "draft"
                rows.append({"team": document.profile.team, "document": document, "status": status})
            groups.append({"league": league, "rows": rows, "unassigned": team_ids == set()})
        ctx["groups"] = groups
        return ctx


class RescueDocumentReviewFormView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, View):
    """Per-team scoring form: one numeric input per rubric question in
    the block(s) this reviewer is assigned to via
    ``ReviewAssignment`` -- a host reviewing sees every block
    regardless (the standard override used throughout ``rescue``), and
    so does a granted reviewer in a league that has never assigned
    *anyone* to *any* block yet (see ``_assigned_block_ids``'s
    docstring). Save-as-draft (leaves ``submitted_at`` as it was) / submit
    (stamps ``submitted_at``) actions -- ``compute_document_scores``
    counts submitted reviews only, so a draft save on an already
    submitted review still replaces the counted scores."""

    template_name = "rescue/document_review_form.html"

    def _load(self, request):
        """``(league, team, document, review, allowed_block_ids)`` for this
        request -- the shared preamble of ``get`` and ``post``."""
        from core.models import Team

        league = _require_review_league(self.league)
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=league)
        _refuse_if_conflicted(request.user, league, team)
        if self.tournament.is_archived:
            # Read-only: show what exists, insert nothing (a POST never gets here).
            document = get_object_or_404(_league_documents(league), profile__team=team)
            review = DocumentReview.objects.filter(
                document=document, reviewer=request.user
            ).first() or DocumentReview(document=document, reviewer=request.user)
        else:
            profile = get_or_create_team_profile(team)
            document, _created = TeamDocument.objects.get_or_create(
                profile=profile, config=_current_config(league)
            )
            review, _created = DocumentReview.objects.get_or_create(
                document=document, reviewer=request.user
            )
        allowed_block_ids = (
            None
            if self.can_configure_docs()
            else _assigned_block_ids(request.user, league, team=team)
        )
        return league, team, document, review, allowed_block_ids

    def get(self, request, *args, **kwargs):
        league, team, document, review, allowed_block_ids = self._load(request)
        return self._render(
            request, league, team, document, review, allowed_block_ids=allowed_block_ids
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        league, team, document, review, allowed_block_ids = self._load(request)
        rows = _review_questions(league, allowed_block_ids)

        scores = dict(review.scores)
        errors = {}
        for row in rows:
            question = row["question"]
            qid = str(question.id)
            raw = (request.POST.get(qid) or "").strip()
            if not raw:
                scores.pop(qid, None)
                continue
            try:
                numeric = int(raw)
            except ValueError:
                errors[qid] = ["Score must be a whole number."]
                continue
            if question.levels:
                points = sorted({level["points"] for level in question.levels})
                if numeric not in points:
                    errors[qid] = [f"Pick one of the levels ({', '.join(map(str, points))})."]
                    continue
            elif not (question.scale_least <= numeric <= question.scale_most):
                errors[qid] = [
                    f"Score must be between {question.scale_least} and {question.scale_most}."
                ]
                continue
            scores[qid] = numeric

        submit = request.POST.get("action") == "submit"
        if submit and any(
            row["question"].required and str(row["question"].id) not in scores for row in rows
        ):
            errors["__all__"] = ["Every required question must be scored before submitting."]

        if errors:
            return self._render(
                request,
                league,
                team,
                document,
                review,
                rows=rows,
                errors=errors,
                status=400,
                allowed_block_ids=allowed_block_ids,
            )

        review.scores = scores
        update_fields = ["scores", "updated_at"]
        if submit:
            review.submitted_at = timezone.now()
            update_fields.append("submitted_at")
        review.save(update_fields=update_fields)
        messages.success(request, "Review submitted." if submit else "Draft saved.")
        return redirect(review_path("team", self.tournament, league, team_pk=team.pk))

    def _render(
        self,
        request,
        league,
        team,
        document,
        review,
        *,
        rows=None,
        errors=None,
        status=200,
        allowed_block_ids=None,
    ):
        rows = rows if rows is not None else _review_questions(league, allowed_block_ids)
        # The team's submission, read-only, for reviewers whose assignments
        # cover this team (hosts always) -- the same flattening the team
        # portal uses, so answers render identically.
        config = _current_config(league)
        answer_blocks = (
            _render_blocks(config, document)
            if config is not None and _covers_team(allowed_block_ids)
            else None
        )
        versions, shown = [], None
        if answer_blocks is not None and document.pk:
            on_time = document.on_time_version()
            versions = [
                {"version": v, "on_time": on_time is not None and v.pk == on_time.pk}
                for v in document.versions.select_related("saved_by")
            ]
            # ``?version=<pk>`` opens one kept version; the newest is the one shown above.
            wanted = request.GET.get("version", "")
            chosen = next((r for r in versions if str(r["version"].pk) == wanted), None)
            if chosen is not None:
                shown = {
                    "version": chosen["version"],
                    "on_time": chosen["on_time"],
                    "blocks": render_version_blocks(config, document, chosen["version"]),
                }
        errors = errors or {}
        rendered = [
            {
                "question": row["question"],
                "block": row["block"],
                "value": review.scores.get(str(row["question"].id), ""),
                "errors": errors.get(str(row["question"].id)) or [],
            }
            for row in rows
        ]
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": league,
                "team": team,
                "document": document,
                "review": review,
                "questions": rendered,
                "answer_blocks": answer_blocks,
                "versions": versions,
                "shown_version": shown,
                "form_errors": errors.get("__all__") or [],
                "unassigned": allowed_block_ids is not None and not allowed_block_ids,
            },
            status=status,
        )


class RescueDocumentFileServeView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, View):
    """Stream one team's uploaded document file (picture/movie/pdf/zip) to
    a host or to a reviewer whose assignments cover that team -- the same
    rule that shows the answers on ``RescueDocumentReviewFormView``.
    Mirrors ``rescue.cabinet.CabinetServeView`` (no media route outside
    DEBUG; a MEDIA_URL link would bypass authorization). A file of another
    league or team, or a reviewer not covering the team, 404s."""

    def get(self, request, *args, **kwargs):
        league = _require_review_league(self.league)
        document_file = get_object_or_404(
            DocumentFile.objects.select_related("document__profile__team"),
            pk=kwargs["file_pk"],
            document__profile__team_id=kwargs["team_pk"],
            document__profile__team__league=league,
            **config_filter("document__config"),
        )
        team = document_file.document.profile.team
        if not self.can_configure_docs() and not _covers_team(
            _assigned_block_ids(request.user, league, team=team)
        ):
            raise Http404
        _refuse_if_conflicted(request.user, league, team)
        file_field, filename = document_file.file, document_file.original_name
        if request.GET.get("version"):
            # One kept version's file of this question (kept in storage, C-MAT-1).
            version = get_object_or_404(
                document_file.document.versions, pk=_int_or_none(request.GET["version"])
            )
            kept = version.file_for(document_file.question_id)
            if kept is None:
                raise Http404
            file_field = DocumentFile(file=kept["name"]).file
            filename = kept["original_name"]
        try:
            return FileResponse(file_field.open("rb"), filename=filename, as_attachment=True)
        except FileNotFoundError as exc:
            raise Http404("Document file is missing from storage.") from exc


# ---------------------------------------------------------------------------
# Document score computation (host reporting + rescue.ranking's blended modes)
# ---------------------------------------------------------------------------


def compute_document_scores(league):
    """Rescue's document scores for ``league``: :func:`compute_material_scores` on the
    league's ``document`` config (all zeros when it has none). Kept so ``rescue.ranking``
    and the host reports see the same numbers as before the materials generalisation."""
    config = document_config_for(league)
    if config is None:
        return {team.id: {"score": Decimal(0), "block_titles": []} for team in league.teams.all()}
    return compute_material_scores(config)


def compute_material_scores(config):
    """Compute every team's score for one material (``config``) in one pass --
    gated to submitted reviews from currently authorized reviewers,
    Olympic-trimmed-mean per question at/above ``MINIMUM_REVIEWER``
    reviewers, plain-averaged below it, summed per block, penalty-adjusted
    (``TeamDocument.penalty_percent``), normalized against the
    league's per-block maximum, and weighted.

    League-wide by necessity: the per-block normalization divides by the
    MAX raw score across the whole league, so one team's score cannot be
    computed in isolation.

    ``score_mode="absolute"`` (the soccer materials) scores each team on its own, see
    :func:`_compute_absolute_scores`.

    Returns ``{team_id: {"score": Decimal, "block_titles": [...]}}`` with a
    zero entry for every team in the league."""
    if config.score_mode == DocumentConfig.ScoreMode.ABSOLUTE:
        return _compute_absolute_scores(config)
    league = config.league
    review_blocks = config.review_blocks.prefetch_related("questions")
    teams = list(league.teams.all())
    zero_result = {team.id: {"score": Decimal(0), "block_titles": []} for team in teams}
    if not teams:
        return zero_result

    blocks = []
    for block in review_blocks:
        if block.weight == 0:
            continue
        questions = list(block.questions.all())
        if not questions:
            continue
        blocks.append((block, questions))
    if not blocks:
        return zero_result

    authorized_reviewer_ids = set(
        DocumentReviewer.objects.filter(league=league).values_list("user_id", flat=True)
    )

    documents = {d.profile.team_id: d for d in config.team_documents.select_related("profile")}
    reviews_by_document = defaultdict(list)
    if documents:
        submitted_reviews = DocumentReview.objects.filter(
            document_id__in=[d.id for d in documents.values()], submitted_at__isnull=False
        )
        for review in submitted_reviews:
            if review.reviewer_id in authorized_reviewer_ids:
                reviews_by_document[review.document_id].append(review)

    raw_by_team = {}
    for team in teams:
        document = documents.get(team.id)
        reviews = reviews_by_document.get(document.id, []) if document else []
        penalty_percent = Decimal(document.penalty_percent) if document else Decimal(0)
        penalty_multiplier = (Decimal(100) - penalty_percent) / Decimal(100)

        block_scores = {}
        for block, questions in blocks:
            block_total = Decimal(0)
            for question in questions:
                qid = str(question.id)
                ratings = [
                    Decimal(str(review.scores[qid]))
                    for review in reviews
                    if review.scores.get(qid) not in (None, "")
                ]
                n = len(ratings)
                if n >= MINIMUM_REVIEWER:
                    question_score = (sum(ratings) - min(ratings) - max(ratings)) / Decimal(n - 2)
                elif n > 0:
                    question_score = sum(ratings) / Decimal(n)
                else:
                    question_score = Decimal(0)
                block_total += question_score
            block_scores[block.id] = block_total * penalty_multiplier
        raw_by_team[team.id] = block_scores

    max_by_block = {
        block.id: max((raw_by_team[t.id][block.id] for t in teams), default=Decimal(0))
        for block, _questions in blocks
    }

    result = {}
    for team in teams:
        total = Decimal(0)
        block_titles = []
        for block, _questions in blocks:
            raw = raw_by_team[team.id][block.id]
            max_score = max_by_block[block.id]
            normalized = (raw / max_score) if max_score else Decimal(0)
            total += normalized * block.weight
            block_titles.append(
                {
                    "block_id": block.id,
                    "title": block.title,
                    "weight": block.weight,
                    "raw_score": raw,
                    "normalized_score": normalized,
                }
            )
        result[team.id] = {"score": total, "block_titles": block_titles}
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


def material_max_points(config) -> Decimal:
    """The most the material can give: the "Maximum points" setting is the source of truth
    (V4-6); ``ranking_points`` is only the weight derived from it, and the fallback for rows
    that never had a maximum."""
    maximum = (config.scoring or {}).get("max_points")
    if maximum is not None:
        return Decimal(str(maximum))
    if config.ranking_points is not None:
        return Decimal(config.ranking_points)
    return Decimal(0)


def _compute_absolute_scores(config):
    """Absolute points (the soccer materials), with no comparison between teams.

    Per question the reviewers' level points are averaged (trimmed from five reviewers on).
    The rubric items count as the mean of each item's share of its top level, scaled to the
    material's points less the bonus points; bonus items add their average points on top. The
    total is capped at the material's points and reduced by the team's penalty percent (a late
    hand-in's, or the host's). Drafts and reviews by people without a reviewer row do not count.

    TDP (7 points, 2 of them bonus): four items at the top level give 5, two bonus items 2,
    7 in all. Returns ``{team_id: {"score": Decimal, "reviewed": bool, "max_points": Decimal,
    "block_titles": []}}`` with an entry for every team of the league.
    """
    league = config.league
    max_points = material_max_points(config)
    bonus_total = Decimal(str((config.scoring or {}).get("bonus_points", 0)))
    questions = [q for block in config.review_blocks.all() for q in block.questions.all()]
    authorized = set(
        DocumentReviewer.objects.filter(league=league).values_list("user_id", flat=True)
    )
    documents = {d.profile.team_id: d for d in config.team_documents.select_related("profile")}
    reviews_by_document = defaultdict(list)
    if documents:
        for review in DocumentReview.objects.filter(
            document_id__in=[d.id for d in documents.values()], submitted_at__isnull=False
        ):
            if review.reviewer_id in authorized:
                reviews_by_document[review.document_id].append(review)

    def top(question):
        points = [Decimal(str(level["points"])) for level in question.levels or []]
        return max(points) if points else Decimal(question.scale_most)

    result = {}
    for team in league.teams.all():
        document = documents.get(team.id)
        reviews = reviews_by_document.get(document.id, []) if document else []
        shares, bonus = [], Decimal(0)
        for question in questions:
            qid = str(question.id)
            ratings = [
                Decimal(str(r.scores[qid])) for r in reviews if r.scores.get(qid) not in (None, "")
            ]
            average = _question_average(ratings)
            if question.bonus:
                bonus += min(average, top(question))
            elif top(question):
                shares.append(average / top(question))
        core = (sum(shares) / Decimal(len(shares))) if shares else Decimal(0)
        score = min(core * (max_points - bonus_total) + bonus, max_points)
        penalty = Decimal(document.penalty_percent) if document else Decimal(0)
        score = score * (Decimal(100) - penalty) / Decimal(100)
        result[team.id] = {
            "score": score.quantize(Decimal("0.01")),
            "reviewed": bool(reviews),
            "max_points": max_points,
            "block_titles": [],
        }
    return result


def _int_or_none(value):
    try:
        return int(value)
    except TypeError, ValueError:
        return None
