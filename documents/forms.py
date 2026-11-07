"""Forms for documents, Cabinet, review and surveys."""

import json
from datetime import timedelta

from django import forms
from django.utils import timezone

from core.models import League, Team
from core.widgets import PickList, team_league_group
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    Document,
    DocumentType,
    ReviewBlock,
    Reviewer,
    Submission,
    Survey,
    validate_blocks_shape,
    validate_questions_shape,
)
from rescue.forms import PICTURE_EXTENSIONS, localize_datetime_fields


class ReviewAssignmentForm(forms.Form):
    """Add grants on ``documents.review.ReviewAssignmentView``: every ticked block for every
    ticked reviewer. ``team`` with none ticked means "every team in the league"
    (``ReviewAssignment.team`` nullable); several teams give one grant each."""

    review_block = forms.ModelMultipleChoiceField(
        queryset=ReviewBlock.objects.none(),
        widget=PickList(rows=6, noun="blocks selected"),
        label="Blocks",
    )
    reviewer = forms.ModelMultipleChoiceField(
        queryset=Reviewer.objects.none(),
        widget=PickList(rows=6, noun="reviewers selected"),
        label="Reviewers",
    )
    team = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=PickList(rows=6, noun="teams selected"),
        label="Teams",
        help_text="None ticked: every team.",
    )

    def __init__(self, *args, config, **kwargs):
        super().__init__(*args, **kwargs)
        league = config.league
        self.fields["review_block"].queryset = ReviewBlock.objects.filter(document=config)
        self.fields["reviewer"].queryset = Reviewer.objects.filter(league=league).select_related(
            "user"
        )
        self.fields["team"].queryset = league.teams.order_by("name")


class ReviewAssignmentCsvImportForm(forms.Form):
    """Upload a bulk reviewer-assignment CSV (Review config -> Assignments
    -> CSV import): columns ``ReviewerEmail``, ``BlockTitle``, ``TeamName``
    (``TeamName`` optional, blank applies to every team)."""

    file = forms.FileField()


class CabinetFileUploadForm(forms.Form):
    """Upload one file into a Cabinet folder (league- or team-scoped).

    A plain Form, not a ModelForm: the target folder (league vs team) is
    resolved by the view from the URL, not from form data -- there is
    nothing here to bind directly to a ``CabinetFile`` instance. See
    ``documents/cabinet.py``.
    """

    #: Cabinet is a general file drop (contracts, forms, media handouts)
    #: with no host-configurable limit in the source CMS (a bare
    #: ``multer`` upload with no ``limits``/``fileFilter`` anywhere).
    #: 100MB is a deliberate hardening cap, not parity: generous enough
    #: for PDFs/zips/photos while still bounding a single upload's
    #: storage/memory footprint on shared hosting.
    MAX_FILE_BYTES = 100 * 1024 * 1024

    file = forms.FileField()

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_FILE_BYTES:
            raise forms.ValidationError(
                f"File is too large (max {self.MAX_FILE_BYTES // (1024 * 1024)} MB)."
            )
        return upload


class DocumentSettingsForm(forms.ModelForm):
    """Host-facing config builder for one league's Document Submission
    settings (``documents/submit.py``'s ``DocumentSettingsView``).

    The server-side contract is deliberately unchanged from the earlier
    v1 raw-JSON-only editor: ``blocks_json`` is still a plain ``CharField``
    bound to a hidden/fallback ``<textarea name="blocks_json">``, still
    validated by ``validate_blocks_shape`` in ``clean_blocks_json`` below.
    ``templates/documents/settings.html`` +
    ``static/js/rescue_document_builder.js`` now provide a visual block/
    question add-remove-reorder builder (mirrors the source CMS's Angular
    editor's structure, minus i18n/rich-text/color-picker -- see that JS
    file's own docstring) that serializes into this same field before
    submit, plus an "Edit as JSON" escape hatch that shows the raw
    textarea directly. Either path lands here unchanged.
    """

    blocks_json = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 20, "class": "font-monospace", "spellcheck": "false"}),
        label="Blocks (JSON)",
        help_text=(
            'A JSON array of blocks: [{"block_id": "...", "title": "...", '
            '"questions": [{"question_id": "...", "type": "input|select|scale|'
            'picture|movie|pdf|zip|explanationOnly", "title": "...", "required": true, '
            "...}]}]. Mint a unique string id for every block_id/question_id yourself "
            "(e.g. a UUID) -- these ids are how team answers and uploaded files are addressed. "
            "Only used directly when editing via the raw-JSON fallback; the visual builder "
            "mints ids automatically."
        ),
    )

    class Meta:
        model = Document
        fields = ["enabled", "default_deadline", "max_length"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["default_deadline"].required = False
        localize_datetime_fields(self, tournament, "default_deadline")
        if self.instance.pk and not self.is_bound:
            self.fields["blocks_json"].initial = json.dumps(self.instance.blocks, indent=2)

    def clean_blocks_json(self):
        raw = (self.cleaned_data.get("blocks_json") or "").strip() or "[]"
        try:
            blocks = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Invalid JSON: {exc}") from exc
        errors = validate_blocks_shape(blocks)
        if errors:
            raise forms.ValidationError(errors)
        return blocks

    def save(self, commit=True):
        self.instance.blocks = self.cleaned_data["blocks_json"]
        return super().save(commit=commit)


class TeamDocumentForm(forms.ModelForm):
    """Single-row host edit of one team's document-submission access
    (``documents/submit.py``'s ``RescueTeamDocumentListView``)."""

    class Meta:
        model = Submission
        fields = ["enabled", "public", "deadline", "penalty_percent"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["deadline"].required = False
        localize_datetime_fields(self, tournament, "deadline")


class DocumentFileUploadForm(forms.Form):
    """Validates one file-type document question's upload against the
    per-type extension+size allowlist (migration plan Phase 4/5 section C:
    "deliberate hardening, not parity" -- the source enforces none of this
    server-side): picture <=5MB image/*, movie <=500MB video/mp4,
    pdf <=20MB application/pdf, zip <=50MB application/zip.

    Byte caps are class attributes, not a nested dict, so a test can shrink
    one type's cap via monkeypatch without fabricating an oversized upload
    -- mirrors ``soccer.inspection_forms.RobotPhotoForm.MAX_IMAGE_BYTES``.
    """

    MAX_PICTURE_BYTES = 5 * 1024 * 1024
    MAX_MOVIE_BYTES = 500 * 1024 * 1024
    MAX_PDF_BYTES = 20 * 1024 * 1024
    MAX_ZIP_BYTES = 50 * 1024 * 1024

    #: (max_bytes attr name, allowed extensions, content-type predicate).
    _RULES = {
        "picture": (
            "MAX_PICTURE_BYTES",
            PICTURE_EXTENSIONS,
            lambda ct: ct.startswith("image/"),
        ),
        "movie": ("MAX_MOVIE_BYTES", {".mp4"}, lambda ct: ct == "video/mp4"),
        "pdf": ("MAX_PDF_BYTES", {".pdf"}, lambda ct: ct == "application/pdf"),
        "zip": (
            "MAX_ZIP_BYTES",
            {".zip"},
            lambda ct: ct in ("application/zip", "application/x-zip-compressed"),
        ),
    }

    #: ``file`` questions: extension -> content-type predicate. The config's formats pick the
    #: extensions; each keeps its content-type check.
    _FORMAT_RULES = {
        "pdf": (".pdf", lambda ct: ct == "application/pdf"),
        "png": (".png", lambda ct: ct == "image/png"),
        "jpg": (".jpg", lambda ct: ct == "image/jpeg"),
        "jpeg": (".jpeg", lambda ct: ct == "image/jpeg"),
        "webp": (".webp", lambda ct: ct == "image/webp"),
        "mp4": (".mp4", lambda ct: ct == "video/mp4"),
        "zip": (
            ".zip",
            lambda ct: ct in ("application/zip", "application/x-zip-compressed"),
        ),
    }
    MAX_FILE_BYTES = 20 * 1024 * 1024  # a ``file`` question without a configured size

    file = forms.FileField()

    def __init__(self, *args, question_type, formats=None, max_mb=None, **kwargs):
        if question_type not in DOCUMENT_FILE_QUESTION_TYPES:
            raise ValueError(f"Not a file question type: {question_type!r}")
        super().__init__(*args, **kwargs)
        self.question_type = question_type
        self.formats = [f.lower().lstrip(".") for f in (formats or [])] or ["pdf"]
        self.max_mb = max_mb

    def _rules(self):
        if self.question_type != "file":
            attr, extensions, content_type_ok = self._RULES[self.question_type]
            return getattr(self, attr), extensions, content_type_ok
        known = [self._FORMAT_RULES[f] for f in self.formats if f in self._FORMAT_RULES]
        # jpg and jpeg are one format to a team.
        if any(ext in (".jpg", ".jpeg") for ext, _ in known):
            known += [self._FORMAT_RULES["jpg"], self._FORMAT_RULES["jpeg"]]
        extensions = {ext for ext, _ in known}
        max_bytes = (self.max_mb * 1024 * 1024) if self.max_mb else self.MAX_FILE_BYTES

        def content_type_ok(ct):
            # The type must fit the extension the name carries, not just any allowed format.
            name = (self._name or "").lower()
            return any(ok(ct) for ext, ok in known if name.endswith(ext))

        return max_bytes, extensions, content_type_ok

    _name = ""

    def clean_file(self):
        upload = self.cleaned_data["file"]
        self._name = upload.name
        max_bytes, extensions, content_type_ok = self._rules()
        if upload.size > max_bytes:
            raise forms.ValidationError(f"File is too large (max {max_bytes // (1024 * 1024)} MB).")
        name = (upload.name or "").lower()
        if not any(name.endswith(ext) for ext in extensions):
            raise forms.ValidationError(
                f"Invalid file extension for this question (expected one of {sorted(extensions)})."
            )
        content_type = getattr(upload, "content_type", "") or ""
        if not content_type_ok(content_type):
            raise forms.ValidationError(
                f"Invalid file type for this question (got {content_type or 'unknown'})."
            )
        return upload


class AnswerImageUploadForm(forms.Form):
    """Validates one inline image dropped/pasted/uploaded into a rich-text
    ``input``-answer's Quill editor (``AnswerImageUploadView``).
    Same picture allowlist as ``DocumentFileUploadForm``'s ``picture``
    rule -- these are the same kind of upload (a competitor-supplied image),
    just embedded inline in an answer rather than answering a dedicated
    ``picture``-type question."""

    MAX_IMAGE_BYTES = 5 * 1024 * 1024

    file = forms.ImageField()

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_IMAGE_BYTES:
            raise forms.ValidationError(
                f"Image is too large (max {self.MAX_IMAGE_BYTES // (1024 * 1024)} MB)."
            )
        name = (upload.name or "").lower()
        if not any(name.endswith(ext) for ext in PICTURE_EXTENSIONS):
            raise forms.ValidationError(
                f"Invalid image extension (expected one of {sorted(PICTURE_EXTENSIONS)})."
            )
        return upload


class SurveyCreateForm(forms.ModelForm):
    """Name a brand-new survey. Creation is deliberately bound to the
    builder (mirrors RescueMapCreateForm/RescueMapEditorView): this form
    only exists so 'Create a new survey' can mint a row and redirect
    straight into the builder, never a standalone create form. ``opens_at``/
    ``deadline`` have no model default (required DateTimeFields), so this
    form seeds them with a sensible "open now, due in 30 days" pair --
    the host adjusts both in the builder immediately afterwards."""

    class Meta:
        model = Survey
        fields = ["name"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament

    def save(self, commit=True):
        now = timezone.now()
        self.instance.tournament = self.tournament
        self.instance.opens_at = now
        self.instance.deadline = now + timedelta(days=30)
        return super().save(commit=commit)


class SurveyBuilderForm(forms.ModelForm):
    """Host-facing builder for one Survey's settings + targeting +
    questions (``documents/surveys.py``'s ``SurveyBuilderView``).

    Intentionally minimal v1, same reasoning as
    ``DocumentSettingsForm``: ``questions`` is edited as raw JSON in a
    textarea with strict server-side shape validation on save
    (``validate_questions_shape``), not a rich client-side builder.
    ``leagues``/``teams`` are scoped to this survey's tournament's leagues/teams
    (of any sport, #402) -- both may be left empty, which targets the whole
    tournament (see ``Survey.targets_team``); ``require_targets`` (set for
    callers who are not hosts) makes at least one of them mandatory, and
    ``allowed_leagues`` (a League queryset, set for them too) narrows the choices to
    the leagues they manage, so a committee never targets another sport's teams."""

    questions_json = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 20, "class": "font-monospace", "spellcheck": "false"}),
        label="Questions (JSON)",
        help_text=(
            'A JSON array of questions: [{"question_id": "...", "type": "input|select|'
            'scale|file|teamVote|explanationOnly", "title": "...", "description": "...", '
            '"scale": {"least": 1, "most": 5}, "options": [{"key": "...", "label": '
            '"..."}], "teamvote_leagues": [1, 2]}]. Mint a unique string id for every '
            "question_id yourself (e.g. a UUID) -- this id is how team answers and uploaded "
            "files are addressed. Every question except explanationOnly is required to answer."
        ),
    )

    class Meta:
        model = Survey
        fields = [
            "name",
            "top_description",
            "enabled",
            "opens_at",
            "deadline",
            "allow_reedit",
            "leagues",
            "teams",
        ]
        widgets = {
            "top_description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament, require_targets=False, allowed_leagues=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.require_targets = require_targets
        localize_datetime_fields(self, tournament, "opens_at", "deadline")
        # Widget must be swapped in BEFORE the queryset assignment below:
        # ModelMultipleChoiceField's `queryset` setter propagates choices
        # onto `self.widget` as it runs, so assigning a new widget
        # afterwards would silently discard them (widget.choices stays
        # empty, rendering an empty checkbox list with no error).
        self.fields["leagues"].widget = forms.CheckboxSelectMultiple()
        leagues = tournament.leagues.all()
        if allowed_leagues is not None:
            leagues = leagues.filter(pk__in=[league.pk for league in allowed_leagues])
        self.fields["leagues"].queryset = leagues.order_by("abbrev")
        self.fields["leagues"].required = False
        self.fields["teams"].widget = PickList(group_by=team_league_group)
        self.fields["teams"].queryset = (
            Team.objects.filter(league__in=leagues)
            .select_related("league")
            .order_by("league__abbrev", "name")
        )
        self.fields["teams"].required = False
        if self.instance.pk and not self.is_bound:
            self.fields["questions_json"].initial = json.dumps(self.instance.questions, indent=2)

    def clean_questions_json(self):
        raw = (self.cleaned_data.get("questions_json") or "").strip() or "[]"
        try:
            questions = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Invalid JSON: {exc}") from exc
        errors = validate_questions_shape(questions)
        if errors:
            raise forms.ValidationError(errors)
        return questions

    def clean(self):
        cleaned = super().clean()
        opens_at, deadline = cleaned.get("opens_at"), cleaned.get("deadline")
        if opens_at and deadline and opens_at >= deadline:
            self.add_error("deadline", "Deadline must be after the opening time.")
        if (
            self.require_targets
            and "leagues" in cleaned
            and "teams" in cleaned
            and not cleaned["leagues"]
            and not cleaned["teams"]
        ):
            self.add_error(
                "leagues",
                "Pick at least one league or team: an untargeted survey reaches every team.",
            )
        return cleaned

    def save(self, commit=True):
        self.instance.tournament = self.tournament
        self.instance.questions = self.cleaned_data["questions_json"]
        return super().save(commit=commit)


class SurveyFileUploadForm(forms.Form):
    """Validates one ``file``-type survey question's upload: a single
    application-agnostic 20 MB cap (see ``documents/surveys.py``'s module
    docstring for why, unlike Documents' per-type allowlist). ``MAX_FILE_BYTES``
    is a class attribute, not a nested dict, so a test can shrink it via
    monkeypatch without fabricating an oversized upload -- mirrors
    ``DocumentFileUploadForm``."""

    MAX_FILE_BYTES = 20 * 1024 * 1024

    file = forms.FileField()

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_FILE_BYTES:
            raise forms.ValidationError(
                f"File is too large (max {self.MAX_FILE_BYTES // (1024 * 1024)} MB)."
            )
        return upload


class _JSONField(forms.CharField):
    """A JSON value typed into a textarea; the model's JSONField would show it as one line."""

    widget = forms.Textarea(attrs={"rows": 8, "class": "form-control font-monospace"})

    def __init__(self, *, empty, **kwargs):
        self.empty = empty
        super().__init__(required=False, **kwargs)

    def prepare_value(self, value):
        return value if isinstance(value, str) else json.dumps(value, indent=2)

    def clean(self, value):
        text = super().clean(value)
        try:
            return json.loads(text) if text.strip() else self.empty
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f"Not valid JSON: {exc}") from exc


class DocumentTypeForm(forms.ModelForm):
    """Edit a type of the library (site or tournament copy). The blocks, the rubric and the
    scoring are the same JSON the document settings page edits."""

    formats = forms.CharField(
        required=False,
        label="File formats",
        help_text="Comma separated, e.g. pdf, png. Only for file hand-ins.",
    )
    sport = forms.ChoiceField(
        required=False,
        label="Sport",
        choices=[("", "Any sport"), *League.Type.choices],
    )
    blocks = _JSONField(empty=[], label="Hand-in form (JSON)")
    rubric = _JSONField(empty=[], label="Rubric (JSON)", help_text="Empty for no rubric.")
    scoring = _JSONField(empty={}, label="Scoring (JSON)", help_text="Maximum and bonus points.")

    class Meta:
        model = DocumentType
        fields = [
            "name",
            "description",
            "hand_in",
            "formats",
            "max_file_mb",
            "requirement",
            "counts_toward_ranking",
            "unscored",
            "scope",
            "score_mode",
            "late_policy",
            "late_penalty_percent",
            "deadline_zone",
            "sport",
            "year",
            "blocks",
            "rubric",
            "scoring",
        ]

    def __init__(self, *args, sports=None, **kwargs):
        """``sports``: the league types the caller may file a type under (None = all)."""
        super().__init__(*args, **kwargs)
        if sports is not None:
            self.fields["sport"].choices = [
                (value, label)
                for value, label in self.fields["sport"].choices
                if value == "" or value in sports
            ]
        if self.instance.pk and not self.is_bound:
            self.initial["formats"] = ", ".join(self.instance.formats)

    def clean_formats(self):
        return [
            f.strip().lower().lstrip(".")
            for f in self.cleaned_data["formats"].split(",")
            if f.strip()
        ]

    def clean_blocks(self):
        errors = validate_blocks_shape(self.cleaned_data["blocks"])
        if errors:
            raise forms.ValidationError(errors)
        return self.cleaned_data["blocks"]

    def clean_rubric(self):
        from documents.review import validate_review_blocks_payload

        errors = validate_review_blocks_payload(self.cleaned_data["rubric"])
        if errors:
            raise forms.ValidationError(errors)
        return self.cleaned_data["rubric"]
