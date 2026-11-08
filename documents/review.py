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
from ``documents.submit.Document.blocks`` (the team-facing
submission form) -- reviewers score against the rubric defined here,
not against the submission's own question tree.

**CORRECTION**: an earlier implementation (``RescueDocumentBlockReviewer``,
since removed) wrongly assigned reviewers directly to the submission
form's own ``blocks[]`` JSON entries, conflating two independent
concerns the source keeps apart. This module -- and the migration plan's
"CORRECTION" note dated 2026-07-12 -- is the fix: reviewer assignment now
targets a block/question structure authored here, on
the document editor's Rubric tab, not the submission builder's blocks.

``Reviewer`` (the roster grant) and ``Review``
(one reviewer's submitted scores for one team) stay defined in
``documents.submit`` -- they are the *account* half of review ("can this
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
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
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
from core.picklists import league_filter_groups
from core.richtext import sanitize_host_html
from core.roles import Cap
from core.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.sports import REVIEWERS_LIST
from documents.conflicts import conflict_reasons
from documents.models import (
    MINIMUM_REVIEWER,
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
    Submission,
    SubmissionFile,
)
from documents.submit import _render_blocks, builder_can_load, render_version_blocks


class DocumentScopedMixin:
    """Put first among a review view's bases: ``self.config`` is the document of the ``item``
    URL kwarg, one of this league's (404 for any other)."""

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["item"])

    def review_page(self, page, **extra):
        """URL of review page ``page`` of this document."""
        return review_path(page, self.tournament, self.league, item=self.config.pk, **extra)


def review_path(page, tournament, league, *, item, **extra):
    """URL of a review page (``config``, ``assignments``, ``status``, ``queue``, ``team``,
    ``file``) of the document ``item`` (its pk)."""
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, "item": item, **extra}
    return reverse(f"documents:review_{page}", kwargs=kwargs)


def points_line(maximum) -> str:
    """The rubric tab's read-only line."""
    return f"Max {Decimal(str(maximum)).normalize():f} points"


def _document_blocks(config):
    """The rubric blocks of ``config``."""
    return ReviewBlock.objects.filter(document=config)


def _document_submissions(config):
    """The teams' submissions of ``config``."""
    return Submission.objects.filter(document=config)


def _review_assignments(config):
    """``config``'s reviewer assignments."""
    return ReviewAssignment.objects.filter(review_block__document=config)


# ---------------------------------------------------------------------------
# Review config builder: validate + diff-sync a posted block/question tree
# ---------------------------------------------------------------------------


def _is_whole_number(value) -> bool:
    """An int, or a finite float with no fractional part (``json.loads`` also yields NaN)."""
    return isinstance(value, int) or (isinstance(value, float) and value.is_integer())


def validate_review_blocks_payload(blocks):
    """Validate the shape of a posted review-block JSON tree (the
    ``review_builder.js`` POST contract) before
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
    first -- this function assumes well-shaped input. ``config`` is the document the rubric
    belongs to."""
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
                document=config,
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
            # The Rescue builder posts no levels: leave a rubric's levels alone.
            if "levels" in question:
                fields["levels"] = question["levels"] or None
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


class ReviewConfigView(
    DocumentScopedMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    """The rubric lives on the document editor's Rubric tab; this old URL goes there."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        url = reverse(
            "documents:settings",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.league.abbrev,
                "pk": self.config.pk,
            },
        )
        return redirect(f"{url}?tab=rubric")


class PostedRubric:
    """The rubric panel of a combined editor save: ``rubric_json`` (and ``rubric_editor``), which
    ``review_builder.js`` writes on submit. Nothing posted (a wide document, or the script did
    not run) means ``present`` is false and the rubric is left alone -- never "remove every
    block", which would also delete their reviewer assignments."""

    def __init__(self, post):
        self.raw = post.get("rubric_json") or ""
        self.present = bool(self.raw.strip())
        self.from_raw_editor = post.get("rubric_editor") == "json"
        self.payload = None
        self.errors = []
        if self.present:
            try:
                self.payload = json.loads(self.raw)
                self.errors = validate_review_blocks_payload(self.payload)
            except json.JSONDecodeError as exc:
                self.errors = [f"Invalid JSON: {exc}"]

    def context(self, saved, points):
        """What the builder panel needs. Re-render what the host submitted, not the saved rows:
        the builder seeds from the posted blocks when it can load them; otherwise, or when the
        save came from the raw editor (whose extra keys the builder would drop), the text reopens
        in the raw editor and the builder keeps the saved blocks so saving never writes ``[]``."""
        seed, raw = saved, None
        if self.present:
            if not self.from_raw_editor and builder_can_load(self.payload):
                seed = self.payload
            else:
                raw = self.raw
        return {
            "seed": seed,
            "raw_rubric_json": raw,
            "rubric_errors": [f"Rubric: {e}" for e in self.errors],
            "points": points,
        }


def rubric_seed(blocks):
    """The builder's seed (the JSON shape of ``sync_review_blocks``) of review ``blocks``."""
    return [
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
                }
                for question in block.questions.all()
            ],
        }
        for block in blocks.prefetch_related("questions")
    ]


# ---------------------------------------------------------------------------
# Host: reviewer assignment (the Documents -> Reviewers tab) + CSV import
# ---------------------------------------------------------------------------


def reviewers_path(tournament, *, document=None, sport="") -> str:
    """URL of the Reviewers tab, narrowed to ``document`` (a pk or a ``Document``)."""
    query = {"sport": sport, "document": getattr(document, "pk", document) or ""}
    query = {key: value for key, value in query.items() if value}
    url = reverse("documents:reviewers", kwargs={"slug": tournament.slug})
    return f"{url}?{urlencode(query)}" if query else url


def assignable_documents(leagues) -> list:
    """The documents of ``leagues`` that have a rubric: reviewers are assigned to its sections."""
    return list(
        Document.objects.filter(league__in=leagues, review_blocks__isnull=False)
        .select_related("league")
        .distinct()
        .order_by(models.F("league__order").asc(), "league__name", "order", "id")
    )


class ReviewAssignmentView(DocumentScopedMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    """The old per-document assignment page: now the Reviewers tab narrowed to the document."""

    required_caps = Cap.DOCS_CONFIGURE

    def get(self, request, *args, **kwargs):
        return redirect(reviewers_path(self.tournament, document=self.config))


class AssignmentActions:
    """Assigning reviewers on the Reviewers tab (``documents.hub.ReviewersView``): the add row
    (sections + reviewers + optional teams, a conflict confirmation), remove, and a CSV bulk
    import (``ReviewerEmail``, ``BlockTitle``, ``TeamName``; ``TeamName`` blank means every
    team) that is a preview-then-confirm two-step. Several reviewers may share a section (a
    judging panel) and one reviewer may cover several sections. Needs ``self.leagues()`` (the
    leagues the caller configures documents in), ``self.tournament`` and ``self.sport``."""

    def _import_key(self) -> str:
        return f"review_assignment_import:{self.tournament.pk}"

    def _back(self, document=None):
        return redirect(reviewers_path(self.tournament, document=document, sport=self.sport))

    def _document(self, raw) -> Document:
        """The posted document: 404 for none, 403 for one of a league the caller does not
        configure."""
        if not str(raw or "").isdigit():
            raise Http404
        config = get_object_or_404(
            Document.objects.select_related("league"),
            pk=raw,
            tournament=self.tournament,
            league__isnull=False,
        )
        self._require_league(config.league_id)
        return config

    def _require_league(self, league_id):
        if league_id not in {league.pk for league in self.leagues(all_sports=True)}:
            raise PermissionDenied

    def assignment_action(self, request, action):
        """The response for a posted assignment ``action``, ``None`` for any other."""
        handlers = {
            "add": self._add,
            "remove": self._remove,
            "csv_preview": self._csv_preview,
            "csv_execute": self._csv_execute,
        }
        handler = handlers.get(action)
        return handler(request) if handler else None

    def _add(self, request):
        from documents.forms import ReviewAssignmentForm

        config = self._document(request.POST.get("document"))
        form = ReviewAssignmentForm(request.POST, config=config)
        if not form.is_valid():
            messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
            return self._back(config)
        # No section ticked: every section of the document.
        blocks = list(form.cleaned_data["review_block"]) or list(_document_blocks(config))
        reviewers = list(form.cleaned_data["reviewer"])
        teams = list(form.cleaned_data["team"]) or [None]
        # Conflicts of interest first, for the whole batch: one unconfirmed pair stops it.
        confirmed_pairs = set()
        unconfirmed = []
        for reviewer in reviewers:
            real_teams = [t for t in teams if t is not None]
            found = _conflicts(reviewer.user, config, real_teams) if real_teams else {}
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
            return self._back(config)
        created_count = existing = 0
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
                        _assignment, created = ReviewAssignment.objects.get_or_create(
                            review_block=block,
                            reviewer=reviewer,
                            team=team,
                            defaults={"conflict_confirmed": confirmed},
                        )
                        created_count += created
                        existing += not created
        if created_count == 1 and not existing:
            team = teams[0]
            messages.success(
                request,
                f'Assigned {reviewers[0].user.email} to "{blocks[0].title}"'
                + (f" for {team.name}." if team else " (all teams)."),
            )
        elif created_count:
            messages.success(request, f"Added {created_count} assignment(s).")
        if created_count and teams == [None]:
            for reviewer in reviewers:
                skipped = len(_conflicts(reviewer.user, config))
                if skipped:
                    messages.info(
                        request,
                        f"{skipped} team(s) are left out for {reviewer.user.email} because of "
                        "a conflict of interest.",
                    )
        if existing == 1 and not created_count:
            messages.info(request, "That assignment already exists.")
        elif existing:
            messages.info(request, f"{existing} assignment(s) already existed.")
        return self._back(config)

    def _remove(self, request):
        pks = [pk for pk in request.POST.getlist("assignment_pk") if pk.isdigit()]
        assignments = list(
            ReviewAssignment.objects.filter(pk__in=pks).select_related("review_block")
        )
        for assignment in assignments:
            self._require_league(assignment.review_block.league_id)
        for assignment in assignments:
            assignment.delete()
        messages.success(request, "Assignment removed.")
        return self._back(assignments[0].review_block.document_id if assignments else None)

    def _csv_preview(self, request):
        from documents.forms import ReviewAssignmentCsvImportForm

        config = self._document(request.POST.get("document"))
        league = config.league
        form = ReviewAssignmentCsvImportForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Choose a CSV file.")
            return self._back(config)

        raw = decode_upload(request.FILES["file"])
        if isinstance(raw, ParsedImport):
            messages.error(request, " ".join(raw.file_errors))
            return self._back(config)
        reader = csv.DictReader(io.StringIO(raw))
        expected = {"ReviewerEmail", "BlockTitle"}
        if not expected.issubset(set(reader.fieldnames or [])):
            messages.error(
                request, "CSV must have columns: ReviewerEmail, BlockTitle, TeamName (optional)."
            )
            return self._back(config)

        blocks_by_title = {b.title.strip().lower(): b for b in _document_blocks(config)}
        reviewers_by_email = {
            r.user.email.lower(): r
            for r in Reviewer.objects.filter(league=league).select_related("user")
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
            if team and _conflicts(reviewer.user, config, [team]).get(team.pk):
                errors.append(
                    f"Row {i}: {reviewer.user.email} has a conflict of interest with {team.name}; "
                    "assign them by hand and confirm it."
                )
                continue
            rows.append(
                {
                    "reviewer_id": reviewer.id,
                    "reviewer_email": reviewer.user.email,
                    "document_name": config.name,
                    "block_id": block.id,
                    "block_title": block.title,
                    "team_id": team.id if team else None,
                    "team_name": team.name if team else "All teams",
                }
            )

        if errors:
            extra = f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""
            messages.error(request, " ".join(errors[:5]) + extra)
            return self._back(config)
        if not rows:
            messages.warning(request, "No rows found in that CSV.")
            return self._back(config)

        request.session[self._import_key()] = rows
        messages.info(request, f"Previewing {len(rows)} assignment(s) below -- confirm to import.")
        return self._back(config)

    def _csv_execute(self, request):
        rows = request.session.pop(self._import_key(), None)
        if not rows:
            messages.error(request, "Nothing to import -- upload a CSV first.")
            return self._back()
        allowed = set(
            ReviewBlock.objects.filter(
                pk__in={row["block_id"] for row in rows},
                league__in=self.leagues(all_sports=True),
            ).values_list("pk", flat=True)
        )
        rows = [row for row in rows if row["block_id"] in allowed]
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
        block = ReviewBlock.objects.filter(pk=rows[0]["block_id"]).first() if rows else None
        return self._back(block.document_id if block else None)

    def assignment_context(self) -> dict:
        """The assignment half of the tab: the league and document filters, the add row for the
        chosen document, and the assignments of the filtered scope."""
        from documents.forms import ReviewAssignmentCsvImportForm, ReviewAssignmentForm

        leagues = self.leagues()
        mine = {league.pk for league in leagues}
        spec = FilterSpec(
            key=sport_key(REVIEWERS_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within=mine),
                "document": lambda raw: (
                    raw
                    if raw.isdigit()
                    and len(raw) < 19
                    and Document.objects.filter(pk=raw, league__in=mine).exists()
                    else None
                ),
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        league_ids = {league.pk for league in state.values.get("league", [])}
        documents = assignable_documents(
            [league for league in leagues if not league_ids or league.pk in league_ids]
        )
        chosen = next((d for d in documents if str(d.pk) == state.values.get("document")), None)
        if chosen is None:
            state.values.pop("document", None)  # a saved document the league filter leaves out
            if len(documents) == 1:
                chosen = documents[0]
        scope = [chosen] if chosen else documents
        assignments = (
            ReviewAssignment.objects.filter(review_block__document__in=scope)
            .select_related("review_block__document__league", "reviewer__user", "team")
            .order_by(
                "review_block__document__league__order",
                "review_block__document__order",
                "review_block__document_id",
                "review_block__order",
                "review_block_id",
                "reviewer__user__email",
                "team__name",
            )
        )
        # One row per document, section and reviewer, listing their teams.
        grouped: dict[tuple, dict] = {}
        for assignment in assignments:
            key = (assignment.review_block_id, assignment.reviewer_id)
            row = grouped.setdefault(
                key,
                {
                    "document": assignment.review_block.document,
                    "block": assignment.review_block,
                    "reviewer": assignment.reviewer,
                    "all_teams": False,
                    "teams": [],
                    "pks": [],
                },
            )
            row["pks"].append(assignment.pk)
            if assignment.team_id is None:
                row["all_teams"] = True
            else:
                row["teams"].append(assignment)
        everything = ReviewAssignment.objects.filter(review_block__document__league__in=leagues)
        total = everything.values("review_block_id", "reviewer_id").distinct().count()
        return {
            **filter_bar_context(
                spec,
                state,
                shown=len(grouped),
                total=total,
                noun="assignment",
                choices=(
                    (
                        "document",
                        "Document",
                        {str(d.pk): f"{d.league.abbrev} · {d.name}" for d in documents},
                    ),
                ),
            ),
            "league_groups": league_filter_groups(leagues),
            "selected_leagues": sorted(league_ids),
            "documents": documents,
            "document": chosen,
            "assignments": list(grouped.values()),
            "add_form": ReviewAssignmentForm(config=chosen) if chosen else None,
            "csv_form": ReviewAssignmentCsvImportForm(),
            "csv_preview": self.request.session.get(self._import_key()),
        }


# ---------------------------------------------------------------------------
# Host: per-reviewer completion status + reminder emails
# ---------------------------------------------------------------------------


class ReviewStatusView(DocumentScopedMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Per-reviewer completion status across every block/team they're
    assigned, with a per-reviewer "send reminder" action listing only
    their remaining (not-yet-submitted) assignments -- completed
    reviewers are left out of the reminder body entirely, and a reviewer
    with zero pending work has no reminder to send at all."""

    required_caps = Cap.DOCS_CONFIGURE

    template_name = "documents/review_status.html"

    def get(self, request, *args, **kwargs):
        league = self.config.league
        return render(request, self.template_name, self._context(league))

    def post(self, request, *args, **kwargs):
        league = self.config.league
        reviewer = get_object_or_404(Reviewer, pk=request.POST.get("reviewer_pk"), league=league)
        back = redirect(self.review_page("status"))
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

    def _pending_rows(self, league, reviewer):
        """Every (team, block) ``reviewer`` is assigned to review in
        ``league`` that they have not yet submitted. A submitted
        ``Review`` covers every block assigned to that
        reviewer for that team at once (one row per document+reviewer),
        so "done" is all-or-nothing per team, not per block."""
        teams = list(league.teams.all())
        blocks = list(_document_blocks(self.config))
        assignments = list(_review_assignments(self.config).filter(reviewer=reviewer))
        if not assignments or not blocks:
            return []

        all_team_block_ids = {a.review_block_id for a in assignments if a.team_id is None}
        team_specific = defaultdict(set)
        for assignment in assignments:
            if assignment.team_id:
                team_specific[assignment.team_id].add(assignment.review_block_id)

        documents_by_team = {
            d.portal.team_id: d for d in _document_submissions(self.config).select_related("portal")
        }
        done_team_ids = set()
        if documents_by_team:
            submitted = Review.objects.filter(
                submission_id__in=[d.id for d in documents_by_team.values()],
                reviewer=reviewer.user,
                submitted_at__isnull=False,
            ).select_related("submission__portal")
            done_team_ids = {review.submission.portal.team_id for review in submitted}

        blocks_by_id = {b.id: b for b in blocks}
        conflicts = _conflicts(reviewer.user, self.config)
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

    def _conflicted_reviews(self, league):
        """Submitted reviews whose reviewer has a conflict with the team now (V4-15). They keep
        counting in the score; this only makes them visible. A host's confirmed assignment
        lifts the conflict, as it does for new reviews."""
        documents = {
            d.pk: d.portal.team
            for d in _document_submissions(self.config).select_related("portal__team")
        }
        if not documents:
            return []
        by_reviewer = defaultdict(dict)
        for review in Review.objects.filter(
            submission_id__in=list(documents), submitted_at__isnull=False
        ).select_related("reviewer"):
            by_reviewer[review.reviewer].update(
                {documents[review.submission_id].pk: documents[review.submission_id]}
            )
        authorized = {r.user_id: r for r in Reviewer.objects.filter(league=league)}
        flagged = []
        for user, teams in by_reviewer.items():
            if user.pk not in authorized:
                continue  # their reviews do not count at all
            conflicts = _conflicts(user, self.config, list(teams.values()))
            confirmed = set(
                _review_assignments(self.config)
                .filter(reviewer__user=user, conflict_confirmed=True)
                .values_list("team_id", flat=True)
            )
            for team_id, team in teams.items():
                if conflicts.get(team_id) and team_id not in confirmed:
                    flagged.append({"reviewer": user, "team": team, "reasons": conflicts[team_id]})
        flagged.sort(key=lambda f: (f["reviewer"].email, f["team"].name))
        return flagged

    def _context(self, league):
        reviewers = list(Reviewer.objects.filter(league=league).select_related("user"))
        rows = []
        for reviewer in reviewers:
            has_assignments = _review_assignments(self.config).filter(reviewer=reviewer).exists()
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


class _ReviewerOrHostRequiredMixin(DocumentScopedMixin, RoleRequiredMixin):
    """Allow staff who configure this league's documents, or a user granted
    ``Reviewer`` for this league. Source: ``auth.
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


def _assigned_block_ids(user, config, team=None):
    """Block ids ``user`` is assigned to review in ``league``, via their
    ``Reviewer`` grant.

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
    qs = _review_assignments(config)
    if not qs.exists():
        return None
    qs = qs.filter(reviewer__user=user)
    if team is not None:
        qs = qs.filter(models.Q(team=team) | models.Q(team__isnull=True))
    return set(qs.values_list("review_block_id", flat=True))


def _conflicts(user, config, teams=None) -> dict[int, list[str]]:
    """Conflicts of interest of ``user`` with the teams of ``config``'s league."""
    return conflict_reasons(user, config.league, teams)


def is_conflicted(user, config, team) -> list[str]:
    """Why ``user`` may not review ``team`` (empty: they may). A host's explicit, confirmed
    assignment of the reviewer to this team lifts the conflict (the confirmation is logged)."""
    reasons = _conflicts(user, config, [team]).get(team.pk, [])
    if (
        reasons
        and _review_assignments(config)
        .filter(reviewer__user=user, team=team, conflict_confirmed=True)
        .exists()
    ):
        return []
    return reasons


def _refuse_if_conflicted(user, config, team):
    if reasons := is_conflicted(user, config, team):
        raise PermissionDenied(
            "You have a conflict of interest with this team: " + "; ".join(reasons)
        )


def _covers_team(allowed_block_ids) -> bool:
    """Whether an ``_assigned_block_ids(user, league, team=team)`` result
    lets the reviewer see that team's submission: unrestricted (``None``)
    or at least one block assigned for that team / all teams."""
    return allowed_block_ids is None or bool(allowed_block_ids)


def _review_questions(config, allowed_block_ids=None):
    """Every ``ReviewQuestion`` in ``league``'s review blocks, each
    paired with its parent block -- optionally restricted to
    ``allowed_block_ids`` (see ``_assigned_block_ids``)."""
    blocks = _document_blocks(config).prefetch_related("questions")
    if allowed_block_ids is not None:
        blocks = blocks.filter(id__in=allowed_block_ids)
    return [
        {"question": question, "block": block}
        for block in blocks
        for question in block.questions.all()
    ]


def _with_has_files(documents):
    """Annotate ``has_files``: file questions are stored as
    ``SubmissionFile`` rows, not in ``answers``, so an upload-only
    submission still counts as a submission in the review lists."""
    return documents.annotate(
        has_files=models.Exists(SubmissionFile.objects.filter(submission=models.OuterRef("pk")))
    )


class ReviewQueueView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, TemplateView):
    """Every team in the league with a document submission, plus this
    reviewer's own progress on each. Every reviewer sees every team's
    row (the ``Reviewer`` grant is whole-league, not
    per-team); what differs per reviewer is *which questions* they're
    asked to score once they open a team -- see
    ``ReviewFormView``, filtered by
    ``ReviewAssignment``."""

    template_name = "documents/review_queue.html"

    def get(self, request, *args, **kwargs):
        league = self.config.league
        documents = (
            _with_has_files(_document_submissions(self.config))
            .select_related("portal__team")
            .order_by("portal__team__name")
        )
        my_reviews = {
            review.submission_id: review
            for review in Review.objects.filter(
                submission__document=self.config, reviewer=request.user
            )
        }
        is_host = self.can_configure_docs()
        conflicts = _conflicts(request.user, self.config)
        rows = [
            {
                "team": document.portal.team,
                "document": document,
                "review": my_reviews.get(document.id),
                "conflict": conflicts.get(document.portal.team_id),
            }
            for document in documents
            # A reviewer never sees a team they are conflicted with; a host sees it, marked.
            if is_host or document.portal.team_id not in conflicts
        ]
        assigned_ids = None if is_host else _assigned_block_ids(request.user, self.config)
        assigned_block_titles = (
            list(
                _document_blocks(self.config)
                .filter(id__in=assigned_ids)
                .values_list("title", flat=True)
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


class MyReviewsView(TournamentScopedMixin, TemplateView):
    """The signed-in reviewer's reviews across every league they hold a ``Reviewer`` grant for
    in this tournament: each league lists its documents that are on, each linking to that
    document's queue.

    Like "My matches", a user with nothing to list gets a 404 -- hosts included, since their
    entry point is the Documents hub. The grant counts as visibility on a private tournament,
    same as ``_ReviewerOrHostRequiredMixin``."""

    template_name = "documents/my_reviews.html"

    def _grants(self, user):
        if not user.is_authenticated:
            return Reviewer.objects.none()
        return Reviewer.objects.filter(
            user=user, league__tournament=self.tournament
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
        leagues = sorted((grant.league for grant in self.grants), key=lambda x: (x.order, x.name))
        configs = {}
        for config in Document.objects.on().filter(league__in=leagues):
            configs.setdefault(config.league_id, []).append(config)
        ctx["groups"] = [
            {"league": league, "configs": configs.get(league.pk, [])} for league in leagues
        ]
        return ctx


class ReviewFormView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, View):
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

    template_name = "documents/review_form.html"

    def _load(self, request):
        """``(league, team, document, review, allowed_block_ids)`` for this
        request -- the shared preamble of ``get`` and ``post``."""
        from core.models import Team

        league = self.config.league
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=league)
        _refuse_if_conflicted(request.user, self.config, team)
        if self.tournament.is_archived:
            # Read-only: show what exists, insert nothing (a POST never gets here).
            document = get_object_or_404(_document_submissions(self.config), portal__team=team)
            review = Review.objects.filter(
                submission=document, reviewer=request.user
            ).first() or Review(submission=document, reviewer=request.user)
        else:
            profile = team.portal
            document, _created = Submission.objects.get_or_create(
                portal=profile, document=self.config
            )
            review, _created = Review.objects.get_or_create(
                submission=document, reviewer=request.user
            )
        allowed_block_ids = (
            None
            if self.can_configure_docs()
            else _assigned_block_ids(request.user, self.config, team=team)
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
        rows = _review_questions(self.config, allowed_block_ids)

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
        return redirect(self.review_page("team", team_pk=team.pk))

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
        rows = rows if rows is not None else _review_questions(self.config, allowed_block_ids)
        # The team's submission, read-only, for reviewers whose assignments
        # cover this team (hosts always) -- the same flattening the team
        # portal uses, so answers render identically.
        config = self.config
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


class ReviewFileServeView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, View):
    """Stream one team's uploaded document file (picture/movie/pdf/zip) to
    a host or to a reviewer whose assignments cover that team -- the same
    rule that shows the answers on ``ReviewFormView``.
    Mirrors ``documents.cabinet.CabinetServeView`` (no media route outside
    DEBUG; a MEDIA_URL link would bypass authorization). A file of another
    league or team, or a reviewer not covering the team, 404s."""

    def get(self, request, *args, **kwargs):
        league = self.config.league
        document_file = get_object_or_404(
            SubmissionFile.objects.select_related("submission__portal__team"),
            pk=kwargs["file_pk"],
            submission__portal__team_id=kwargs["team_pk"],
            submission__portal__team__league=league,
            submission__document=self.config,
        )
        team = document_file.submission.portal.team
        if not self.can_configure_docs() and not _covers_team(
            _assigned_block_ids(request.user, self.config, team=team)
        ):
            raise Http404
        _refuse_if_conflicted(request.user, self.config, team)
        file_field, filename = document_file.file, document_file.original_name
        if request.GET.get("version"):
            # One kept version's file of this question (kept in storage, C-MAT-1).
            version = get_object_or_404(
                document_file.submission.versions, pk=_int_or_none(request.GET["version"])
            )
            kept = version.file_for(document_file.question_id)
            if kept is None:
                raise Http404
            file_field = SubmissionFile(file=kept["name"]).file
            filename = kept["original_name"]
        try:
            return FileResponse(file_field.open("rb"), filename=filename, as_attachment=True)
        except FileNotFoundError as exc:
            raise Http404("Document file is missing from storage.") from exc


def compute_document_scores(config):
    """Compute every team's score for one material (``config``) in one pass --
    gated to submitted reviews from currently authorized reviewers,
    Olympic-trimmed-mean per question at/above ``MINIMUM_REVIEWER``
    reviewers, plain-averaged below it, summed per block, penalty-adjusted
    (``Submission.penalty_percent``), normalized against the
    league's per-block maximum, and weighted.

    League-wide by necessity: the per-block normalization divides by the
    MAX raw score across the whole league, so one team's score cannot be
    computed in isolation.

    ``score_mode="absolute"`` (the soccer materials) scores each team on its own, see
    :func:`_compute_absolute_scores`.

    Returns ``{team_id: {"score": Decimal, "block_titles": [...]}}`` with a
    zero entry for every team in the league."""
    if config.score_mode == Document.ScoreMode.ABSOLUTE:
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
        Reviewer.objects.filter(league=league).values_list("user_id", flat=True)
    )

    documents = {d.portal.team_id: d for d in config.submissions.select_related("portal")}
    reviews_by_document = defaultdict(list)
    if documents:
        submitted_reviews = Review.objects.filter(
            submission_id__in=[d.id for d in documents.values()], submitted_at__isnull=False
        )
        for review in submitted_reviews:
            if review.reviewer_id in authorized_reviewer_ids:
                reviews_by_document[review.submission_id].append(review)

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


def question_top(question) -> Decimal:
    """The most a rubric question can give: its highest level, else the end of its scale. Works
    on a ``ReviewQuestion`` and on a payload dict."""
    get = question.get if isinstance(question, dict) else lambda k: getattr(question, k)
    points = [Decimal(str(level["points"])) for level in get("levels") or []]
    return max(points) if points else Decimal(str(get("scale_most") or 0))


def payload_max_points(payload) -> Decimal:
    """The maximum of a rubric tree (the payload of ``sync_review_blocks``): every question's top."""
    return sum(
        (question_top(q) for block in payload or [] for q in block.get("questions") or []),
        Decimal(0),
    )


def document_max_points(config) -> Decimal:
    """The most the document can give: the sum of its rubric questions' tops (0 with no rubric).
    Derived on every read, never stored."""
    return sum(
        (question_top(q) for block in config.review_blocks.all() for q in block.questions.all()),
        Decimal(0),
    )


def _compute_absolute_scores(config):
    """Absolute points (the soccer materials), with no comparison between teams.

    Per question the reviewers' level points are averaged (trimmed from five reviewers on).
    The points are the sum of each question's average level points, out of the sum of the questions'
    highest levels; the total is reduced by the team's penalty percent (a late hand-in's, or the
    host's). Drafts and reviews by people without a reviewer row do not count.

    Returns ``{team_id: {"score": Decimal, "reviewed": bool, "max_points": Decimal,
    "block_titles": []}}`` with an entry for every team of the league.
    """
    league = config.league
    max_points = document_max_points(config)
    questions = [q for block in config.review_blocks.all() for q in block.questions.all()]
    authorized = set(Reviewer.objects.filter(league=league).values_list("user_id", flat=True))
    documents = {d.portal.team_id: d for d in config.submissions.select_related("portal")}
    reviews_by_document = defaultdict(list)
    if documents:
        for review in Review.objects.filter(
            submission_id__in=[d.id for d in documents.values()], submitted_at__isnull=False
        ):
            if review.reviewer_id in authorized:
                reviews_by_document[review.submission_id].append(review)

    result = {}
    for team in league.teams.all():
        document = documents.get(team.id)
        reviews = reviews_by_document.get(document.id, []) if document else []
        earned = Decimal(0)
        for question in questions:
            qid = str(question.id)
            ratings = [
                Decimal(str(r.scores[qid])) for r in reviews if r.scores.get(qid) not in (None, "")
            ]
            earned += min(_question_average(ratings), question_top(question))
        score = min(earned, max_points)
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
