"""Forms for documents, Cabinet, review and surveys."""

import json
from datetime import timedelta

from django import forms
from django.utils import timezone

from core.models import League, Team, tournament_tz
from core.richtext import sanitize_host_html
from core.widgets import PickList, team_league_group
from documents.deadlines import AOE_VALUE, zone_groups, zone_regions, zone_tz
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
from documents.types import default_blocks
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


def _question_shape(blocks):
    """What the host can have changed in the team-facing questions: titles, ids, types and
    the required flag. The visual builder adds keys the catalogue questions lack (block
    weight, description, max length), so a plain ``==`` never matched after a visual save
    and a hand-in mode change kept the old mode's questions (V4-2)."""
    return [
        (
            block.get("block_id"),
            block.get("title") or "",
            [
                (q.get("question_id"), q.get("type"), q.get("title") or "", bool(q.get("required")))
                for q in block.get("questions") or []
            ],
        )
        for block in blocks or []
    ]


#: Pre-filled in the file-formats box when a material has none, so a file hand-in saves
#: without the host having to know the names.
DEFAULT_FILE_FORMATS = ("pdf", "png", "jpg", "webp", "mp4", "zip")


def name_taken(league, name, *, exclude_pk=None, tournament=None):
    """Whether ``league`` already has a document called ``name``. With no league (a document for
    everyone or for one sport) it is the tournament's league-less documents that count."""
    if league is None:
        qs = Document.objects.filter(tournament=tournament, league__isnull=True, name__iexact=name)
    else:
        qs = Document.objects.filter(league=league, name__iexact=name)
    return qs.exclude(pk=exclude_pk).exists() if exclude_pk else qs.exists()


class DocumentForm(forms.ModelForm):
    """Host-facing settings of one document: what teams see, how it is handed in, its deadline,
    scope, scoring and question tree. ``blocks_json`` is the question tree: the visual builder
    (``static/js/document_builder.js``) fills it, or the host edits the raw JSON; either path is
    checked by ``validate_blocks_shape``."""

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

    deadline_zone = forms.ChoiceField(
        label="Deadline zone",
        required=False,
        choices=[(AOE_VALUE, "Anywhere on Earth (UTC-12)")],
        initial="aoe",
        help_text=(
            "The deadline is read in this zone. Anywhere on Earth is the last place where the "
            "day ends: 23:59 there is met by every team while it is still that day somewhere."
        ),
    )
    description = forms.CharField(
        required=False,
        label="Description",
        widget=forms.Textarea(attrs={"rows": 6, "data-rich-text": "1", "data-cabinet-picker": "1"}),
        help_text="What teams read above the upload box. Attach a file from the Cabinet.",
    )
    name = forms.CharField(
        max_length=120,
        required=False,
        label="Name",
        help_text="What teams and organizers see for this document. Unique within the league.",
    )
    scope = forms.ChoiceField(
        required=False,
        label="Who hands this in",
        choices=[],
    )
    formats = forms.CharField(
        required=False,
        label="File formats",
        help_text="Comma-separated, for file hand-in. Pre-filled with the usual ones; remove any you do not want.",
    )
    scoring_max_points = forms.DecimalField(
        label="Maximum points",
        min_value=0,
        decimal_places=2,
        required=False,
        help_text="The most this document can give. Its weight in the league's document score is set on the Documents page.",
    )
    unscored = forms.BooleanField(
        required=False,
        label="Unscored submission",
        help_text=(
            "Collected and reviewed, but gives no number and is left out of the ranking and "
            "its total. The page only shows whether it was reviewed."
        ),
    )
    scoring_bonus_points = forms.DecimalField(
        label="Of which bonus points", min_value=0, decimal_places=2, required=False
    )

    class Meta:
        model = Document
        fields = [
            "requirement",
            "hand_in",
            "max_file_mb",
            "default_deadline",
            "late_policy",
            "late_penalty_percent",
            "counts_toward_ranking",
            "max_length",
        ]

    ORDER = (
        "name",
        "scope",
        "description",
        "requirement",
        "hand_in",
        "formats",
        "max_file_mb",
        "deadline_zone",
        "default_deadline",
        "late_policy",
        "late_penalty_percent",
        "unscored",
        "counts_toward_ranking",
        "scoring_max_points",
        "scoring_bonus_points",
        "max_length",
    )

    def __init__(self, *args, tournament, wide, league_ids, **kwargs):
        super().__init__(*args, **kwargs)
        self._tournament = tournament
        self.fields["default_deadline"].required = False
        localize_datetime_fields(self, tournament, "default_deadline")
        if self.instance.pk and not self.is_bound:
            self.fields["blocks_json"].initial = json.dumps(self.instance.blocks, indent=2)
        # What the caller may move a document to: a league-less scope needs its sport in ``wide``, a league
        # needs the Documents capability there.
        self._wide, self._league_ids = wide, league_ids
        instance = self.instance
        self.fields["name"].initial = instance.name
        self.fields["deadline_zone"].choices = zone_groups(tournament)
        # A document with no deadline yet starts on AoE; one saved in the tournament zone (blank)
        # keeps it; any other keeps the zone it was set in.
        stored = instance.deadline_zone or tournament_tz(tournament).key
        zone = (self.data.get("deadline_zone") if self.is_bound else None) or (
            stored if instance.default_deadline else AOE_VALUE
        )
        self.fields["deadline_zone"].initial = zone
        if zone != tournament_tz(tournament).key:
            # Read and show the deadline field in the chosen zone instead of the tournament's.
            tz = zone_tz(zone, tournament)
            self.fields["default_deadline"].tz = tz
            label = "Anywhere on Earth (UTC-12)" if zone == AOE_VALUE else zone
            self.fields["default_deadline"].help_text = f"Time zone: {label}."
        self.fields["description"].initial = instance.description
        self.fields["formats"].initial = ", ".join(instance.file_formats or DEFAULT_FILE_FORMATS)
        scoring = instance.scoring or {}
        maximum = scoring.get("max_points")
        self.fields["scoring_max_points"].initial = maximum
        self.fields["unscored"].initial = instance.is_unscored
        self.fields["counts_toward_ranking"].help_text = "Ignored while the submission is unscored."
        self.fields["scoring_bonus_points"].initial = scoring.get("bonus_points")
        self._init_scope()

    # -- Who hands this in (P-M3) ---------------------------------------------------------
    def _can_widen(self) -> bool:
        """Only an unscored document with no rubric can be handed in by more than one league: a
        scored or reviewed document has its own rubric, reviewers and award ranking per league."""
        instance = self.instance
        return bool(instance.pk and instance.is_unscored and not instance.review_blocks.exists())

    def _scope_value(self) -> str:
        instance = self.instance
        if instance.league_id:
            return f"league:{instance.league_id}"
        return "soccer" if instance.sport else "everyone"

    def _init_scope(self):
        instance = self.instance
        field = self.fields["scope"]
        self._soccer_leagues = list(
            League.objects.filter(
                tournament=self._tournament, league_type=League.Type.SOCCER, pk__in=self._league_ids
            ).order_by("order", "name")
        )
        if self._can_widen() and self._wide:
            choices = []
            if "" in self._wide:
                choices.append(("everyone", "Everyone (all teams of the tournament)"))
            choices.append(("soccer", "All soccer teams"))
            choices += [
                (f"league:{lg.pk}", f"One league: {lg.abbrev} {lg.name}")
                for lg in self._soccer_leagues
            ]
            field.help_text = ""
        elif instance.league_id:
            choices = [(self._scope_value(), f"This league only ({instance.league.abbrev})")]
            if instance.type_id is not None:
                choices.append(("together", "These leagues (created together)"))
            field.help_text = (
                "Scored or reviewed documents belong to one league, or to several leagues that "
                "were created together: each league has its own rubric, reviewers and award "
                "ranking. An unscored document with no rubric can be handed in by everyone or by "
                "all soccer teams."
            )
        else:
            choices = [(self._scope_value(), instance.scope_label)]
        field.choices = choices
        shared = bool(instance.shared_key)
        field.initial = (
            "together"
            if shared and instance.league_id and not self._can_widen()
            else (self._scope_value())
        )

    def clean_scope(self):
        value = self.cleaned_data.get("scope") or self.fields["scope"].initial
        if value in ("everyone", "soccer") and self.data.get("unscored") in (None, "", "off"):
            raise forms.ValidationError(
                "Only an unscored document can be handed in by everyone or by all soccer teams."
            )
        return value

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split()) or self.instance.name
        if not name:
            raise forms.ValidationError("Give the document a name.")
        if name_taken(
            self.instance.league,
            name,
            exclude_pk=self.instance.pk,
            tournament=self._tournament,
        ):
            raise forms.ValidationError(
                f"This league already has a document called {name}."
                if self.instance.league_id
                else f"There is already a document for everyone called {name}."
            )
        return name

    def clean_description(self):
        return sanitize_host_html(self.cleaned_data.get("description") or "")

    def clean_formats(self):
        formats = [f.strip().lower().lstrip(".") for f in self.cleaned_data["formats"].split(",")]
        formats = [f for f in formats if f]
        known = set(DocumentFileUploadForm._FORMAT_RULES)
        unknown = [f for f in formats if f not in known]
        if unknown:
            raise forms.ValidationError(f"Unknown format(s): {', '.join(unknown)}.")
        return formats

    def clean(self):
        cleaned = super().clean()
        # An empty list used to fall back to pdf-only at upload time without saying so (V4-24).
        if (
            cleaned.get("hand_in") == Document.HandIn.FILE
            and "formats" in cleaned
            and not cleaned["formats"]
        ):
            self.add_error("formats", "Name at least one file format for a file hand-in.")
        target = cleaned.get("scope")
        name = cleaned.get("name")
        if target and name and target != self._scope_value() and target != "together":
            league = self._target_league(target)
            if name_taken(league, name, exclude_pk=self.instance.pk, tournament=self._tournament):
                self.add_error(
                    "scope",
                    f"{name} is already a document of {league.abbrev}."
                    if league
                    else f"There is already a document for everyone called {name}.",
                )
        maximum, bonus = cleaned.get("scoring_max_points"), cleaned.get("scoring_bonus_points")
        if maximum is not None and bonus is not None and bonus > maximum:
            self.add_error(
                "scoring_bonus_points",
                f"The bonus points ({bonus:f}) are part of the maximum ({maximum:f}) and can't "
                "be higher than it.",
            )
        return cleaned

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

    def clean_late_penalty_percent(self):
        return self.cleaned_data["late_penalty_percent"] or 0

    def _target_league(self, scope):
        """The league a ``league:<pk>`` scope names, else ``None`` (a league-less scope)."""
        if scope.startswith("league:"):
            return next((lg for lg in self._soccer_leagues if f"league:{lg.pk}" == scope), None)
        return None

    def _apply_scope(self, saved, scope):
        """Move ``saved`` to ``scope`` (not saved yet). Wider scopes drop the "created together"
        link: the document is then one row of its own."""
        offered = {value for value, _label in self.fields["scope"].choices}
        wider = ("everyone", "soccer", *(f"league:{lg.pk}" for lg in self._soccer_leagues))
        if scope in wider and scope not in offered:
            return  # never move a document to a scope the form did not offer
        if scope == "everyone":
            saved.league, saved.sport, saved.shared_key = None, "", None
        elif scope == "soccer":
            saved.league, saved.sport, saved.shared_key = None, League.Type.SOCCER, None
        elif scope.startswith("league:"):
            league = self._target_league(scope)
            if league is not None and league.pk != saved.league_id:
                saved.league, saved.sport, saved.shared_key = league, "", None
            elif "together" in offered and saved.shared_key:
                saved.shared_key = None  # "This league only" on a row that was linked

    def save(self, commit=True):
        instance = self.instance
        previous_hand_in = (
            Document.objects.filter(pk=instance.pk).values_list("hand_in", flat=True).first()
        )
        unchanged_blocks = _question_shape(self.cleaned_data["blocks_json"]) == _question_shape(
            instance.blocks
        )
        instance.blocks = self.cleaned_data["blocks_json"]
        instance.name = self.cleaned_data["name"]
        instance.description = self.cleaned_data["description"]
        zone = self.cleaned_data.get("deadline_zone")
        if zone:
            instance.deadline_zone = "" if zone == tournament_tz(self._tournament).key else zone
        instance.file_formats = self.cleaned_data["formats"]
        scoring = dict(instance.scoring or {})
        for field, key in (
            ("scoring_max_points", "max_points"),
            ("scoring_bonus_points", "bonus_points"),
        ):
            value = self.cleaned_data.get(field)
            if value is not None:
                scoring[key] = float(value)
        scoring["unscored"] = bool(self.cleaned_data.get("unscored"))
        instance.scoring = scoring
        saved = super().save(commit=False)
        scope = self.cleaned_data.get("scope")
        if scope and scope != "together":
            self._apply_scope(saved, scope)
        if scoring["unscored"]:
            saved.counts_toward_ranking = False
        # A changed hand-in mode with the questions left alone swaps in that mode's questions.
        if previous_hand_in and previous_hand_in != instance.hand_in and unchanged_blocks:
            instance.blocks = default_blocks(instance.hand_in, instance.name)
        if commit:
            saved.save()
        return saved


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
    ``DocumentForm``: ``questions`` is edited as raw JSON in a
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
    """Edit a template of the library (site or tournament copy): the document settings page's
    fields and block builder. The rubric has its own page (``TypeRubricView``)."""

    formats = forms.CharField(
        required=False,
        label="File formats",
        help_text="Comma separated, e.g. pdf, png. Only for file hand-ins.",
    )
    description = forms.CharField(
        required=False,
        label="Description",
        widget=forms.Textarea(attrs={"rows": 6, "data-rich-text": "1"}),
        help_text="What teams read above the upload box.",
    )
    deadline_zone = forms.ChoiceField(
        required=False,
        label="Deadline zone",
        choices=[
            ("", "Not set (the tournament's zone)"),
            (AOE_VALUE, "Anywhere on Earth (UTC-12)"),
            *zone_regions(),
        ],
        help_text="The zone a document made from this template reads its deadline in.",
    )
    sport = forms.ChoiceField(
        required=False,
        label="Sport",
        choices=[("", "Any sport"), *League.Type.choices],
    )
    blocks = _JSONField(empty=[], label="Hand-in form (JSON)")
    scoring_max_points = DocumentForm.base_fields["scoring_max_points"]
    scoring_bonus_points = DocumentForm.base_fields["scoring_bonus_points"]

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
            "score_mode",
            "late_policy",
            "late_penalty_percent",
            "deadline_zone",
            "sport",
            "year",
            "blocks",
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
            scoring = self.instance.scoring or {}
            self.initial["scoring_max_points"] = scoring.get("max_points")
            self.initial["scoring_bonus_points"] = scoring.get("bonus_points")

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

    def save(self, commit=True):
        scoring = dict(self.instance.scoring or {})
        for field, key in (
            ("scoring_max_points", "max_points"),
            ("scoring_bonus_points", "bonus_points"),
        ):
            value = self.cleaned_data.get(field)
            if value is None:
                scoring.pop(key, None)
            else:
                scoring[key] = float(value)
        self.instance.scoring = scoring
        return super().save(commit=commit)

    def clean_description(self):
        return sanitize_host_html(self.cleaned_data.get("description") or "")
