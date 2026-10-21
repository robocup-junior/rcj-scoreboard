"""Document review configuration (rubric blocks/questions), reviewer
roster + block-level assignment (optionally team-scoped, optionally
coupled to the existing ``soccer.Referee`` model), CSV bulk-assignment,
per-reviewer completion status + reminder emails, and the reviewer-
facing queue/scoring form + Olympic-trimmed-mean score computation.

Source CMS surface: ``documents.leagues[].review[]`` (a real per-league
array of rubric blocks, each with its own ``questions[]`` -- see
``rcj-rescue-cms-1/views/document/review_editor.pug``), reviewer/team
assignment (``assignedReviewers`` on each review block, optionally
scoped to specific teams), and the CSV-import + reminder-email tooling
on the reviewer roster screen. This is a genuinely SEPARATE structure
from ``rescue.documents.RescueDocumentConfig.blocks`` (the team-facing
submission form) -- reviewers score against the rubric defined here,
not against the submission's own question tree.

**CORRECTION**: an earlier implementation (``RescueDocumentBlockReviewer``,
since removed) wrongly assigned reviewers directly to the submission
form's own ``blocks[]`` JSON entries, conflating two independent
concerns the source keeps apart. This module -- and the migration plan's
"CORRECTION" note dated 2026-07-12 -- is the fix: reviewer assignment now
targets a block/question structure authored here, on
``RescueReviewConfigView``, not the submission builder's blocks.

``RescueDocumentReviewer`` (the roster grant) and ``RescueDocumentReview``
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
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.mail_models import OutboundEmail
from core.mail_views import send_outbound_email
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    RoleRequiredMixin,
    TournamentScopedMixin,
)
from core.richtext import sanitize_host_html
from core.roles import Cap
from core.scopes import tournaments_visible_to
from rescue.documents import (
    MINIMUM_REVIEWER,
    RescueDocumentConfig,
    RescueDocumentFile,
    RescueDocumentReview,
    RescueDocumentReviewer,
    RescueTeamDocument,
    _builder_can_load,
    _render_blocks,
    _require_rescue_league,
)
from rescue.portal import get_or_create_team_profile
from soccer.models import Referee

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class RescueReviewBlock(models.Model):
    """A scorable rubric section within one league's review configuration.

    ``client_key`` is a UUID minted once by the browser-side builder
    (``static/js/rescue_review_builder.js``) and never regenerated -- it
    is the stable identity ``sync_review_blocks`` diffs the posted tree
    against on every save (this feature reuses the "single big POST, JS
    builder" UX from ``rescue_document_builder.js``, but persists into
    real relational rows rather than a JSONField, since block/question
    identity here is referenced by ``RescueReviewAssignment`` and joined
    against for scoring -- the migration plan's JSON-vs-column rule:
    "promote to real columns when ... permission-checked ... or
    aggregated"). A real Django PK would not exist yet for a block the
    user just added client-side, so it cannot be the identity the client
    round-trips."""

    league = models.ForeignKey(
        "core.League", on_delete=models.CASCADE, related_name="rescue_review_blocks"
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
                fields=["league", "client_key"], name="rescuereviewblock_one_per_key"
            ),
        ]

    def __str__(self):
        return f"{self.title} ({self.league})"


class RescueReviewQuestion(models.Model):
    """One scale rubric question (default 1-6, host-configurable bounds)
    within a :class:`RescueReviewBlock`. ``description`` is the rubric
    text a reviewer reads before voting -- host-authored, sanitized like
    Mail compose bodies (``core.richtext.sanitize_host_html``), NOT the
    team-authored ``sanitize_answer_html`` used for submission answers
    (different trust level, see that module's docstring)."""

    review_block = models.ForeignKey(
        RescueReviewBlock, on_delete=models.CASCADE, related_name="questions"
    )
    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True, default="")
    scale_least = models.IntegerField(default=1)
    scale_most = models.IntegerField(default=6)
    required = models.BooleanField(default=True)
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


class RescueReviewAssignment(models.Model):
    """Grants one already-granted :class:`~rescue.documents.RescueDocumentReviewer`
    the right to score one :class:`RescueReviewBlock` -- optionally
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
        RescueReviewBlock, on_delete=models.CASCADE, related_name="assignments"
    )
    reviewer = models.ForeignKey(
        RescueDocumentReviewer, on_delete=models.CASCADE, related_name="block_assignments"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )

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

    return errors


@transaction.atomic
def sync_review_blocks(league, payload):
    """Diff-sync a posted, already-validated block/question tree onto
    :class:`RescueReviewBlock`/:class:`RescueReviewQuestion` rows for
    ``league``, keyed by client-minted ``client_key``: create missing,
    update existing, delete anything no longer present. Cascades
    (``RescueReviewAssignment`` rows for a removed block) via the FK's
    ``on_delete=CASCADE``.

    Caller MUST validate with :func:`validate_review_blocks_payload`
    first -- this function assumes well-shaped input."""
    existing_blocks = {b.client_key: b for b in RescueReviewBlock.objects.filter(league=league)}
    seen_block_keys = set()

    for order, block in enumerate(payload):
        key = block["client_key"]
        seen_block_keys.add(key)
        title = block["title"]
        weight = Decimal(str(block.get("weight", 1) if block.get("weight") is not None else 1))
        row = existing_blocks.get(key)
        if row is None:
            row = RescueReviewBlock.objects.create(
                league=league, client_key=key, title=title, weight=weight, order=order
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
            qrow = existing_questions.get(qkey)
            if qrow is None:
                RescueReviewQuestion.objects.create(review_block=row, client_key=qkey, **fields)
            else:
                for field_name, value in fields.items():
                    setattr(qrow, field_name, value)
                qrow.save(update_fields=list(fields))
        row.questions.exclude(client_key__in=seen_question_keys).delete()

    RescueReviewBlock.objects.filter(league=league).exclude(client_key__in=seen_block_keys).delete()


# ---------------------------------------------------------------------------
# Host: review config builder
# ---------------------------------------------------------------------------


class RescueReviewConfigView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """League-scoped host builder for this league's review blocks +
    rubric questions -- INDEPENDENT of ``rescue.documents.
    RescueDocumentConfigView`` (the team-facing submission form builder).
    See :class:`RescueReviewBlock`'s docstring for why these are two
    separate structures.

    Same visual add/remove/reorder builder pattern as
    ``rescue_document_builder.js``, posting one whole-tree JSON payload
    that :func:`sync_review_blocks` diffs against the existing rows."""

    required_caps = Cap.RESCUE_DOCS_CONFIGURE

    template_name = "rescue/document_review_config.html"

    def _league(self):
        return _require_rescue_league(self.league)

    def get(self, request, *args, **kwargs):
        league = self._league()
        return render(request, self.template_name, self._context(league))

    def post(self, request, *args, **kwargs):
        league = self._league()
        raw = request.POST.get("blocks_json") or "[]"
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            return self._failed_save(request, league, [f"Invalid JSON: {exc}"], raw, None)

        errors = validate_review_blocks_payload(payload)
        if errors:
            return self._failed_save(request, league, errors, raw, payload)

        sync_review_blocks(league, payload)
        messages.success(request, "Review configuration saved.")
        return redirect(
            "rescue:document_review_config", slug=self.tournament.slug, abbrev=league.abbrev
        )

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
        blocks = RescueReviewBlock.objects.filter(league=league).prefetch_related("questions")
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
            "errors": errors or [],
            "raw_blocks_json": None,
        }


# ---------------------------------------------------------------------------
# Host: reviewer roster (accounts + referees) -- moved from rescue.documents
# ---------------------------------------------------------------------------


class RescueDocumentReviewerListView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """League-scoped host screen to grant/revoke document-review rights
    via one full-roster checkbox form -- check who should review this
    league's document submissions, save once (feature request: "I dont
    want to enter email manually again" -- no free-text grant, no per-
    row submit).

    Candidate pool:

    - Every tournament account (``TournamentMembership`` -- hosts),
      every inherited site or region admin, and every rescue staff-role
      holder (``StaffGrant``).
    - Every :class:`soccer.models.Referee` in the tournament with a
      linked login account (feature request: couple reviewer assignment
      with the existing Referee model -- deliberately *every* referee in
      the tournament, not filtered to this league's officiating
      eligibility: reviewing document submissions is independent of
      which leagues a referee is allowed to officiate matches for). A
      referee with no linked account cannot be granted review access --
      there is no request.user to authenticate as -- and is listed
      separately, read-only, with a pointer to link one on the Referees
      screen first, or to add them by email under Users & roles.
    - Any already-granted reviewer outside both pools (an external judge
      from the CMS-migration era) still appears in the roster so their
      grant can be revoked from this same screen -- unchecking them
      removes them, exactly like everyone else.

    This is the account-roster half of review setup; *which block* each
    granted reviewer actually scores is configured separately, on
    :class:`RescueReviewAssignmentView` -- deliberately two screens, not
    one, so "who is allowed to review at all" and "what do they review"
    stay independently editable."""

    required_caps = Cap.RESCUE_DOCS_CONFIGURE

    template_name = "rescue/document_reviewers.html"

    def _league(self):
        return _require_rescue_league(self.league)

    def get(self, request, *args, **kwargs):
        league = self._league()
        return render(request, self.template_name, self._context(league))

    def post(self, request, *args, **kwargs):
        league = self._league()
        roster = self._roster(league)
        # Users covered by a rescue-wide reviewer grant are managed under Users & roles.
        candidates = [row for row in roster if not row["via_grant"]]
        candidate_ids = {row["user"].id for row in candidates}
        checked_ids = {int(v) for v in request.POST.getlist("reviewer") if v.isdigit()}
        checked_ids &= candidate_ids

        existing_ids = set(
            RescueDocumentReviewer.objects.filter(
                league=league, user_id__in=candidate_ids
            ).values_list("user_id", flat=True)
        )
        to_grant = checked_ids - existing_ids
        to_revoke = candidate_ids - checked_ids

        with transaction.atomic():
            if to_revoke:
                RescueDocumentReviewer.objects.filter(league=league, user_id__in=to_revoke).delete()
            for user_id in to_grant:
                RescueDocumentReviewer.objects.create(user_id=user_id, league=league)

        if to_grant and to_revoke:
            messages.success(
                request, f"{len(to_grant)} reviewer(s) granted, {len(to_revoke)} revoked."
            )
        elif to_grant:
            messages.success(request, f"{len(to_grant)} reviewer(s) granted.")
        elif to_revoke:
            messages.success(request, f"{len(to_revoke)} reviewer(s) revoked.")
        else:
            messages.info(request, "No changes.")
        return redirect(
            "rescue:document_reviewers", slug=self.tournament.slug, abbrev=league.abbrev
        )

    def _roster(self, league):
        """Every (user, role_label, reviewer) candidate row -- see class
        docstring for the pool. Excludes referees without a linked
        account (see ``_context``'s ``unlinked_referees``)."""
        from django.contrib.auth import get_user_model

        from core.models import RegionAdmin, StaffGrant, TournamentMembership
        from core.roles import REVIEWER_ROLE, ROLES, Sport

        User = get_user_model()

        def add(user, label):
            row = roster.setdefault(
                user.pk,
                {"user": user, "role_label": "", "reviewer": reviewers_by_user.get(user.pk)},
            )
            labels = [part for part in row["role_label"].split(", ") if part]
            if label not in labels:
                row["role_label"] = ", ".join([*labels, label])

        grant_user_ids = set(
            StaffGrant.objects.filter(tournament=self.tournament, role=REVIEWER_ROLE).values_list(
                "user_id", flat=True
            )
        )
        reviewers_by_user = {
            r.user_id: r
            for r in RescueDocumentReviewer.objects.filter(league=league).select_related("user")
        }
        roster = {}
        for membership in (
            TournamentMembership.objects.filter(tournament=self.tournament)
            .select_related("user")
            .order_by("user__email")
        ):
            roster[membership.user_id] = {
                "user": membership.user,
                "role_label": membership.get_role_display(),
                "reviewer": reviewers_by_user.get(membership.user_id),
            }

        # Inherited admins (the tournament's creator is often one) and rescue role holders.
        for user in User.objects.filter(is_superuser=True, is_active=True).order_by("email"):
            add(user, "Site admin")
        for admin in RegionAdmin.objects.filter(region_id=self.tournament.region_id).select_related(
            "user"
        ):
            add(admin.user, "Region admin")
        for grant in StaffGrant.objects.filter(
            tournament=self.tournament,
            role__in=[key for key, role in ROLES.items() if role.sport == Sport.RESCUE],
        ).select_related("user"):
            add(grant.user, ROLES[grant.role].label)

        for referee in Referee.objects.filter(
            tournament=self.tournament, user__isnull=False
        ).select_related("user"):
            add(referee.user, "Referee")

        # Whatever's left in reviewers_by_user was granted to someone with no
        # TournamentMembership row and no linked-account Referee row -- an
        # external reviewer, still shown so they can be removed here.
        for user_id, reviewer in reviewers_by_user.items():
            if user_id not in roster:
                roster[user_id] = {"user": reviewer.user, "role_label": "", "reviewer": reviewer}

        for row in roster.values():
            row["via_grant"] = row["user"].pk in grant_user_ids
        return sorted(roster.values(), key=lambda row: row["user"].email)

    def _context(self, league):
        unlinked_referees = list(
            Referee.objects.filter(tournament=self.tournament, user__isnull=True).order_by(
                "last_name", "first_name"
            )
        )
        return {
            "tournament": self.tournament,
            "league": league,
            "roster": self._roster(league),
            "unlinked_referees": unlinked_referees,
        }


# ---------------------------------------------------------------------------
# Host: block-level reviewer assignment (optionally team-scoped) + CSV import
# ---------------------------------------------------------------------------


class RescueReviewAssignmentView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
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

    required_caps = Cap.RESCUE_DOCS_CONFIGURE

    template_name = "rescue/document_review_assignments.html"

    def _league(self):
        return _require_rescue_league(self.league)

    def _session_key(self, league):
        return f"rescue_review_assignment_import:{league.id}"

    def _redirect(self, league):
        return redirect(
            "rescue:document_review_assignments", slug=self.tournament.slug, abbrev=league.abbrev
        )

    def get(self, request, *args, **kwargs):
        league = self._league()
        return render(request, self.template_name, self._context(league))

    def post(self, request, *args, **kwargs):
        league = self._league()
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
        assignment, created = RescueReviewAssignment.objects.get_or_create(
            review_block=form.cleaned_data["review_block"],
            reviewer=form.cleaned_data["reviewer"],
            team=form.cleaned_data["team"],
        )
        if created:
            team = assignment.team
            messages.success(
                request,
                f'Assigned {assignment.reviewer.user.email} to "{assignment.review_block.title}"'
                + (f" for {team.name}." if team else " (all teams)."),
            )
        else:
            messages.info(request, "That assignment already exists.")
        return self._redirect(league)

    def _remove(self, request, league):
        RescueReviewAssignment.objects.filter(
            pk=request.POST.get("assignment_pk"), review_block__league=league
        ).delete()
        messages.success(request, "Assignment removed.")
        return self._redirect(league)

    def _csv_preview(self, request, league):
        from rescue.forms import RescueReviewAssignmentCsvImportForm

        form = RescueReviewAssignmentCsvImportForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, "Choose a CSV file.")
            return self._redirect(league)

        raw = request.FILES["file"].read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(raw))
        expected = {"ReviewerEmail", "BlockTitle"}
        if not expected.issubset(set(reader.fieldnames or [])):
            messages.error(
                request, "CSV must have columns: ReviewerEmail, BlockTitle, TeamName (optional)."
            )
            return self._redirect(league)

        blocks_by_title = {
            b.title.strip().lower(): b for b in RescueReviewBlock.objects.filter(league=league)
        }
        reviewers_by_email = {
            r.user.email.lower(): r
            for r in RescueDocumentReviewer.objects.filter(league=league).select_related("user")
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
                _assignment, was_created = RescueReviewAssignment.objects.get_or_create(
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
            RescueReviewAssignment.objects.filter(review_block__league=league)
            .select_related("review_block", "reviewer__user", "team")
            .order_by("review_block__order", "reviewer__user__email")
        )
        return {
            "tournament": self.tournament,
            "league": league,
            "blocks": list(RescueReviewBlock.objects.filter(league=league)),
            "reviewers": list(
                RescueDocumentReviewer.objects.filter(league=league).select_related("user")
            ),
            "assignments": assignments,
            "csv_preview": self.request.session.get(self._session_key(league)),
            "add_form": RescueReviewAssignmentForm(league=league),
            "csv_form": RescueReviewAssignmentCsvImportForm(),
        }


# ---------------------------------------------------------------------------
# Host: per-reviewer completion status + reminder emails
# ---------------------------------------------------------------------------


class RescueReviewStatusView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Per-reviewer completion status across every block/team they're
    assigned, with a per-reviewer "send reminder" action listing only
    their remaining (not-yet-submitted) assignments -- completed
    reviewers are left out of the reminder body entirely, and a reviewer
    with zero pending work has no reminder to send at all."""

    required_caps = Cap.RESCUE_DOCS_CONFIGURE

    template_name = "rescue/document_review_status.html"

    def _league(self):
        return _require_rescue_league(self.league)

    def get(self, request, *args, **kwargs):
        league = self._league()
        return render(request, self.template_name, self._context(league))

    def post(self, request, *args, **kwargs):
        league = self._league()
        reviewer = get_object_or_404(
            RescueDocumentReviewer, pk=request.POST.get("reviewer_pk"), league=league
        )
        rows = self._pending_rows(league, reviewer)
        if not rows:
            messages.info(
                request, f"{reviewer.user.email} has no pending reviews -- nothing to remind about."
            )
            return redirect(
                "rescue:document_review_status", slug=self.tournament.slug, abbrev=league.abbrev
            )

        team_list = "\n".join(f"- {row['team'].name} ({row['block'].title})" for row in rows)
        subject = f"Reminder: {len(rows)} pending document review(s) for {league.name}"
        plain_body = (
            f"Hi {reviewer.user.email},\n\n"
            f"You have {len(rows)} pending document review(s) in {league.name}:\n\n"
            f"{team_list}\n\n"
            "Please complete them at your earliest convenience."
        )
        html_body = "<p>" + plain_body.replace("\n", "<br>") + "</p>"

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
        return redirect(
            "rescue:document_review_status", slug=self.tournament.slug, abbrev=league.abbrev
        )

    @staticmethod
    def _pending_rows(league, reviewer):
        """Every (team, block) ``reviewer`` is assigned to review in
        ``league`` that they have not yet submitted. A submitted
        ``RescueDocumentReview`` covers every block assigned to that
        reviewer for that team at once (one row per document+reviewer),
        so "done" is all-or-nothing per team, not per block."""
        teams = list(league.teams.all())
        blocks = list(RescueReviewBlock.objects.filter(league=league))
        assignments = list(
            RescueReviewAssignment.objects.filter(review_block__league=league, reviewer=reviewer)
        )
        if not assignments or not blocks:
            return []

        all_team_block_ids = {a.review_block_id for a in assignments if a.team_id is None}
        team_specific = defaultdict(set)
        for assignment in assignments:
            if assignment.team_id:
                team_specific[assignment.team_id].add(assignment.review_block_id)

        documents_by_team = {
            d.profile.team_id: d
            for d in RescueTeamDocument.objects.filter(profile__team__league=league).select_related(
                "profile"
            )
        }
        done_team_ids = set()
        if documents_by_team:
            submitted = RescueDocumentReview.objects.filter(
                document_id__in=[d.id for d in documents_by_team.values()],
                reviewer=reviewer.user,
                submitted_at__isnull=False,
            ).select_related("document__profile")
            done_team_ids = {review.document.profile.team_id for review in submitted}

        blocks_by_id = {b.id: b for b in blocks}
        rows = []
        for team in teams:
            if team.id in done_team_ids:
                continue
            assigned_block_ids = all_team_block_ids | team_specific.get(team.id, set())
            for block_id in sorted(assigned_block_ids):
                rows.append({"team": team, "block": blocks_by_id[block_id]})
        return rows

    def _context(self, league):
        reviewers = list(
            RescueDocumentReviewer.objects.filter(league=league).select_related("user")
        )
        rows = []
        for reviewer in reviewers:
            has_assignments = RescueReviewAssignment.objects.filter(
                review_block__league=league, reviewer=reviewer
            ).exists()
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
        return {"tournament": self.tournament, "league": league, "rows": rows}


class _ReviewerOrHostRequiredMixin(RoleRequiredMixin):
    """Allow staff who configure this league's documents, or a user granted
    ``RescueDocumentReviewer`` for this league. Source: ``auth.
    authCompetitionRole(req.user, competitionId, "INTERVIEW")`` is checked
    standalone on the reviewer endpoints -- hosts and the rescue committee
    additionally always pass here via ``Cap.RESCUE_DOCS_CONFIGURE``.

    Overrides ``dispatch`` (rather than just ``has_required_role``)
    because the base ``RoleRequiredMixin`` gates on tournament
    *visibility* (``tournaments_visible_to``, host/region-admin/staff
    membership) before ever reaching the role check -- a reviewer with
    an ``INTERVIEW``-equivalent grant but no ``TournamentMembership`` row
    at all would 404 on a private tournament before this class's own
    role check ever runs, silently making the lightweight reviewer grant
    useless for exactly the "external reviewer, not a full host/committee"
    case it exists for. This mirrors ``ensure_visible``'s check
    but adds the reviewer-grant as a second, rescue-local way to be
    "visible", scoped to this view family only.

    Must combine with ``LeagueScopedMixin`` ahead of this class in the
    bases list -- MRO resolves ``self.league`` from there
    regardless of position."""

    required_role = "hosts and document reviewers"

    def _is_visible(self, user) -> bool:
        if tournaments_visible_to(user).filter(pk=self.tournament.pk).exists():
            return True
        if not user.is_authenticated:
            return False
        return RescueDocumentReviewer.objects.filter(user=user, league=self.league).exists()

    def can_configure_docs(self) -> bool:
        """Whether the caller may configure this league's documents (sees every block)."""
        return Cap.RESCUE_DOCS_CONFIGURE in self.staff.caps(self.league)

    def has_required_role(self, user, tournament) -> bool:
        if self.can_configure_docs():
            return True
        return RescueDocumentReviewer.objects.filter(user=user, league=self.league).exists()

    def dispatch(self, request, *args, **kwargs):
        if not self._is_visible(request.user):
            raise Http404
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied(self.permission_denied_message())
        return super(RoleRequiredMixin, self).dispatch(request, *args, **kwargs)


# ---------------------------------------------------------------------------
# Reviewer: assigned-team queue + per-team scoring form
# ---------------------------------------------------------------------------


def _assigned_block_ids(user, league, team=None):
    """Block ids ``user`` is assigned to review in ``league``, via their
    ``RescueDocumentReviewer`` grant.

    Returns ``None`` -- meaning "unrestricted, see every block" -- when
    this league has not adopted block-level assignment at all yet (zero
    ``RescueReviewAssignment`` rows exist for it): a granted reviewer in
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
    qs = RescueReviewAssignment.objects.filter(review_block__league=league)
    if not qs.exists():
        return None
    qs = qs.filter(reviewer__user=user)
    if team is not None:
        qs = qs.filter(models.Q(team=team) | models.Q(team__isnull=True))
    return set(qs.values_list("review_block_id", flat=True))


def _covers_team(allowed_block_ids) -> bool:
    """Whether an ``_assigned_block_ids(user, league, team=team)`` result
    lets the reviewer see that team's submission: unrestricted (``None``)
    or at least one block assigned for that team / all teams."""
    return allowed_block_ids is None or bool(allowed_block_ids)


def _review_questions(league, allowed_block_ids=None):
    """Every ``RescueReviewQuestion`` in ``league``'s review blocks, each
    paired with its parent block -- optionally restricted to
    ``allowed_block_ids`` (see ``_assigned_block_ids``)."""
    blocks = RescueReviewBlock.objects.filter(league=league).prefetch_related("questions")
    if allowed_block_ids is not None:
        blocks = blocks.filter(id__in=allowed_block_ids)
    return [
        {"question": question, "block": block}
        for block in blocks
        for question in block.questions.all()
    ]


def _with_has_files(documents):
    """Annotate ``has_files``: file questions are stored as
    ``RescueDocumentFile`` rows, not in ``answers``, so an upload-only
    submission still counts as a submission in the review lists."""
    return documents.annotate(
        has_files=models.Exists(RescueDocumentFile.objects.filter(document=models.OuterRef("pk")))
    )


class RescueDocumentReviewQueueView(_ReviewerOrHostRequiredMixin, LeagueScopedMixin, TemplateView):
    """Every team in the league with a document submission, plus this
    reviewer's own progress on each. Every reviewer sees every team's
    row (the ``RescueDocumentReviewer`` grant is whole-league, not
    per-team); what differs per reviewer is *which questions* they're
    asked to score once they open a team -- see
    ``RescueDocumentReviewFormView``, filtered by
    ``RescueReviewAssignment``."""

    template_name = "rescue/document_review_queue.html"

    def get(self, request, *args, **kwargs):
        league = _require_rescue_league(self.league)
        documents = (
            _with_has_files(RescueTeamDocument.objects.filter(profile__team__league=league))
            .select_related("profile__team")
            .order_by("profile__team__name")
        )
        my_reviews = {
            review.document_id: review
            for review in RescueDocumentReview.objects.filter(
                document__profile__team__league=league, reviewer=request.user
            )
        }
        rows = [
            {
                "team": document.profile.team,
                "document": document,
                "review": my_reviews.get(document.id),
            }
            for document in documents
        ]
        is_host = self.can_configure_docs()
        assigned_ids = None if is_host else _assigned_block_ids(request.user, league)
        assigned_block_titles = (
            list(
                RescueReviewBlock.objects.filter(league=league, id__in=assigned_ids).values_list(
                    "title", flat=True
                )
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
    assignments = RescueReviewAssignment.objects.filter(review_block__league=league)
    if not assignments.exists():
        return None
    team_ids = set(assignments.filter(reviewer__user=user).values_list("team_id", flat=True))
    return None if None in team_ids else team_ids


class RescueMyReviewsView(TournamentScopedMixin, TemplateView):
    """The signed-in reviewer's document reviews across every Rescue league
    they hold a ``RescueDocumentReviewer`` grant for in this tournament:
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
            return RescueDocumentReviewer.objects.none()
        return RescueDocumentReviewer.objects.filter(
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
            for review in RescueDocumentReview.objects.filter(
                reviewer=user, document__profile__team__league__in=leagues
            )
        }
        groups = []
        for league in leagues:
            team_ids = _covered_team_ids(user, league)
            documents = _with_has_files(
                RescueTeamDocument.objects.filter(profile__team__league=league)
            )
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
    ``RescueReviewAssignment`` -- a host reviewing sees every block
    regardless (the standard override used throughout ``rescue``), and
    so does a granted reviewer in a league that has never assigned
    *anyone* to *any* block yet (see ``_assigned_block_ids``'s
    docstring). Save-as-draft (leaves ``submitted_at`` as it was) / submit
    (stamps ``submitted_at``) actions -- ``compute_document_scores``
    counts submitted reviews only, so a draft save on an already
    submitted review still replaces the counted scores."""

    template_name = "rescue/document_review_form.html"

    def _team_and_document(self, league):
        from core.models import Team

        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=league)
        profile = get_or_create_team_profile(team)
        document, _created = RescueTeamDocument.objects.get_or_create(profile=profile)
        return team, document

    def get(self, request, *args, **kwargs):
        league = _require_rescue_league(self.league)
        team, document = self._team_and_document(league)
        review, _created = RescueDocumentReview.objects.get_or_create(
            document=document, reviewer=request.user
        )
        is_host = self.can_configure_docs()
        allowed_block_ids = (
            None if is_host else _assigned_block_ids(request.user, league, team=team)
        )
        return self._render(
            request, league, team, document, review, allowed_block_ids=allowed_block_ids
        )

    def post(self, request, *args, **kwargs):
        league = _require_rescue_league(self.league)
        team, document = self._team_and_document(league)
        review, _created = RescueDocumentReview.objects.get_or_create(
            document=document, reviewer=request.user
        )
        is_host = self.can_configure_docs()
        allowed_block_ids = (
            None if is_host else _assigned_block_ids(request.user, league, team=team)
        )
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
            if not (question.scale_least <= numeric <= question.scale_most):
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
        return redirect(
            "rescue:document_review_team",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            team_pk=team.pk,
        )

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
        config = RescueDocumentConfig.objects.filter(league=league).first()
        answer_blocks = (
            _render_blocks(config, document)
            if config is not None and _covers_team(allowed_block_ids)
            else None
        )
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
        league = _require_rescue_league(self.league)
        document_file = get_object_or_404(
            RescueDocumentFile.objects.select_related("document__profile__team"),
            pk=kwargs["file_pk"],
            document__profile__team_id=kwargs["team_pk"],
            document__profile__team__league=league,
        )
        if not self.can_configure_docs() and not _covers_team(
            _assigned_block_ids(request.user, league, team=document_file.document.profile.team)
        ):
            raise Http404
        try:
            return FileResponse(
                document_file.file.open("rb"),
                filename=document_file.original_name,
                as_attachment=True,
            )
        except FileNotFoundError as exc:
            raise Http404("Document file is missing from storage.") from exc


# ---------------------------------------------------------------------------
# Document score computation (host reporting + rescue.ranking's blended modes)
# ---------------------------------------------------------------------------


def compute_document_scores(league):
    """Compute every team's document score for ``league`` in one pass --
    gated to submitted reviews from currently authorized reviewers,
    Olympic-trimmed-mean per question at/above ``MINIMUM_REVIEWER``
    reviewers, plain-averaged below it, summed per block, penalty-adjusted
    (``RescueTeamDocument.penalty_percent``), normalized against the
    league's per-block maximum, and weighted.

    League-wide by necessity: the per-block normalization divides by the
    MAX raw score across the whole league, so one team's score cannot be
    computed in isolation.

    Returns ``{team_id: {"score": Decimal, "block_titles": [...]}}`` with a
    zero entry for every team in the league."""
    review_blocks = RescueReviewBlock.objects.filter(league=league).prefetch_related("questions")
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
        RescueDocumentReviewer.objects.filter(league=league).values_list("user_id", flat=True)
    )

    documents = {
        d.profile.team_id: d
        for d in RescueTeamDocument.objects.filter(profile__team__league=league).select_related(
            "profile"
        )
    }
    reviews_by_document = defaultdict(list)
    if documents:
        submitted_reviews = RescueDocumentReview.objects.filter(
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
