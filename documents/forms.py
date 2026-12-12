"""Forms for documents: the editor, a team's access row, the Cabinet picker upload and templates."""

import json

from django import forms

from core.forms import PICTURE_EXTENSIONS
from core.forms.datetime import localize_datetime_fields
from core.models import League, Team, tournament_tz
from core.richtext import sanitize_host_html
from core.web.widgets import PickList
from documents.deadlines import (
    AOE_CHOICE,
    AOE_VALUE,
    stored_zone,
    zone_groups,
    zone_regions,
    zone_tz,
)
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    Document,
    DocumentType,
    Reviewer,
    ScoringGraph,
    Submission,
    validate_blocks_shape,
)
from documents.types import default_blocks


class ReviewAssignmentForm(forms.Form):
    """Assign reviewers to a whole document on the Reviewers tab
    (``documents.reviewers.AssignmentActions``): every ticked reviewer for every ticked team.
    ``team`` with none ticked means "every team in the league" (``ReviewAssignment.team``
    nullable). Saving writes one grant per rubric section."""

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
        self.fields["reviewer"].queryset = Reviewer.objects.filter(league=league).select_related(
            "user"
        )
        self.fields["team"].queryset = league.teams.order_by("name")
        self.fields["reviewer"].label_from_instance = lambda reviewer: reviewer.user.email


class CabinetFileUploadForm(forms.Form):
    """Upload one file into a Cabinet folder (league- or team-scoped).

    A plain Form, not a ModelForm: the target folder (league vs team) is
    resolved by the view from the URL, not from form data -- there is
    nothing here to bind directly to a ``CabinetFile`` instance. See
    ``documents/cabinet.py``.
    """

    #: Cabinet is a general file drop (contracts, forms, media handouts), so
    #: it has no per-type limits. 100MB is a deliberate cap: generous enough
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
    and a hand-in mode change kept the old mode's questions."""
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


#: Pre-filled in the file-formats box when a document has none, so a file hand-in saves
#: without the host having to know the names.
DEFAULT_FILE_FORMATS = ("pdf", "png", "jpg", "webp", "mp4", "zip")

#: The editor's fields in order up to the deadline zone and after the deadline: the same on a
#: document and a template; a document puts its deadline between them, a template adds ``For``
#: and ``Year`` at the end.
_ORDER_TO_ZONE = (
    "name",
    "description",
    "requirement",
    "hand_in",
    "formats",
    "max_file_mb",
    "deadline_zone",
)
_ORDER_AFTER_DEADLINE = (
    "late_policy",
    "late_penalty_percent",
    "unscored",
    "counts_toward_ranking",
    "max_length",
)


def audience_choices(sports=None) -> list[tuple[str, str]]:
    """The "For" choices of a template: Everyone first, then the sports in the sidebar's order,
    limited to ``sports`` (None: all)."""
    return [
        (value, label)
        for value, label in [("", "Everyone"), *League.Type.ordered_choices()]
        if sports is None or value in sports
    ]


def name_taken(league, name, *, exclude_pk=None):
    """Whether ``league`` already has a document called ``name`` (any case)."""
    qs = Document.objects.filter(league=league, name__iexact=name)
    return qs.exclude(pk=exclude_pk).exists() if exclude_pk else qs.exists()


class _SettingsForm(forms.ModelForm):
    """The settings a document and a template share: the same fields, labels, help texts, order
    and checks. ``blocks_json`` is the question tree: the visual builder
    (``static/js/document_builder.js``) fills it, or the host edits the raw JSON; either path is
    checked by ``validate_blocks_shape``. A subclass says where the file formats are stored
    (``FORMATS_ATTR``), how the unscored flag is (``_store_unscored``, ``_is_unscored``), its
    field ``ORDER`` and the deadline zone choices."""

    FORMATS_ATTR = "file_formats"
    ORDER = ()

    class Meta:
        fields = (
            "requirement",
            "hand_in",
            "max_file_mb",
            "late_policy",
            "late_penalty_percent",
            "counts_toward_ranking",
            "max_length",
        )
        widgets = {
            "requirement": PickList(single=True, label="Requirement"),
            "hand_in": PickList(single=True, label="Hand in"),
            "late_policy": PickList(single=True, label="Late policy"),
        }

    name = forms.CharField(
        max_length=120,
        label="Name",
        help_text="What teams and organizers see for this document.",
    )
    description = forms.CharField(
        required=False,
        label="Description",
        widget=forms.Textarea(attrs={"rows": 6, "data-rich-text": "1"}),
        help_text="What teams read above the upload box.",
    )
    formats = forms.CharField(
        required=False,
        label="File formats",
        help_text="Comma-separated, for file hand-in. Pre-filled with the usual ones; remove any you do not want.",
    )
    deadline_zone = forms.ChoiceField(
        label="Deadline zone",
        required=False,
        choices=[AOE_CHOICE],
        initial=AOE_VALUE,
        widget=PickList(single=True, rows=8, label="Deadline zone"),
        help_text=(
            "The deadline is read in this zone. Anywhere on Earth is the last place where the "
            "day ends: 23:59 there is met by every team while it is still that day somewhere."
        ),
    )
    unscored = forms.BooleanField(
        required=False,
        label="Unscored submission",
        help_text=(
            "Collected and reviewed, but gives no number and is left out of the ranking and "
            "its total. The page only shows whether it was reviewed."
        ),
    )
    blocks_json = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 20, "class": "font-monospace", "spellcheck": "false"}),
        label="Blocks (JSON)",
        help_text=(
            'A JSON array of blocks: [{"block_id": "...", "title": "...", '
            '"questions": [{"question_id": "...", "type": "input|select|choice|'
            'scale|picture|movie|pdf|zip|file|url|explanationOnly", "title": "...", "required": true, '
            "...}]}]. Mint a unique string id for every block_id/question_id yourself "
            "(e.g. a UUID) -- these ids are how team answers and uploaded files are addressed. "
            "Only used directly when editing via the raw-JSON fallback; the visual builder "
            "mints ids automatically."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        self.fields["name"].initial = instance.name
        self.fields["description"].initial = instance.description
        self.fields["formats"].initial = ", ".join(
            getattr(instance, self.FORMATS_ATTR) or DEFAULT_FILE_FORMATS
        )
        self.fields["unscored"].initial = self._is_unscored()
        self.fields["blocks_json"].initial = json.dumps(instance.blocks, indent=2)
        self.fields["counts_toward_ranking"].help_text = "Ignored while the submission is unscored."
        self.fields["max_length"].label = "Max total length"
        self.fields["max_length"].help_text = (
            "Most characters a team may write in all text answers together. Blank for no "
            "limit. A question can also have its own limit."
        )

    def ordered_fields(self):
        """The bound fields of the editor's General tab, in order."""
        return [self[name] for name in self.ORDER]

    def _store_unscored(self, unscored):
        raise NotImplementedError

    def _is_unscored(self):
        raise NotImplementedError

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Give it a name.")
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

    def clean(self):
        cleaned = super().clean()
        # An empty list used to fall back to pdf-only at upload time without saying so.
        if (
            cleaned.get("hand_in") == Document.HandIn.FILE
            and "formats" in cleaned
            and not cleaned["formats"]
        ):
            self.add_error("formats", "Name at least one file format for a file hand-in.")
        if cleaned.get("unscored"):
            cleaned["counts_toward_ranking"] = False
        return cleaned

    def save(self, commit=True):
        instance = self.instance
        cleaned = self.cleaned_data
        instance.name = cleaned["name"]
        instance.description = cleaned["description"]
        instance.blocks = cleaned["blocks_json"]
        setattr(instance, self.FORMATS_ATTR, cleaned["formats"])
        self._store_unscored(bool(cleaned["unscored"]))
        return super().save(commit=commit)


class DocumentForm(_SettingsForm):
    """Host-facing settings of one document: what teams see, how it is handed in, its deadline,
    scoring and question tree. Besides the shared settings it has the deadline (read in the zone
    chosen, defaulting to AoE for a document with none yet), a name unique in the league, and a
    Cabinet picker on the description."""

    ORDER = (*_ORDER_TO_ZONE, "default_deadline", *_ORDER_AFTER_DEADLINE, "scoring_graph")

    class Meta(_SettingsForm.Meta):
        model = Document
        fields = (*_SettingsForm.Meta.fields, "default_deadline", "scoring_graph")

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self._tournament = tournament
        graph = self.fields["scoring_graph"]
        graph.queryset = ScoringGraph.objects.filter(
            tournament=tournament, kind=ScoringGraph.Kind.DOCUMENT, archived=False
        )
        graph.label = "Scoring graph"
        graph.widget.attrs["class"] = "form-select"
        graph.empty_label = "Bundled (trimmed average, late penalty)"
        graph.help_text = "How the reviewers' scores and the late penalty give the points."
        instance = self.instance
        # Read before validation overwrites it; an unsaved (Add document) instance has one too.
        self._previous_hand_in = instance.hand_in
        self.fields["default_deadline"].required = False
        localize_datetime_fields(self, tournament, "default_deadline")
        self.fields["name"].help_text += " Unique within the league."
        self.fields["description"].widget.attrs["data-cabinet-picker"] = "1"
        self.fields["description"].help_text += " Attach a file from the Cabinet."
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
            self.fields["default_deadline"].tournament_timezone = tz
            label = AOE_CHOICE[1] if zone == AOE_VALUE else zone
            self.fields["default_deadline"].help_text = f"Time zone: {label}."

    def _store_unscored(self, unscored):
        scoring = dict(self.instance.scoring or {})
        scoring["unscored"] = unscored
        self.instance.scoring = scoring

    def _is_unscored(self):
        return self.instance.is_unscored

    def clean_name(self):
        name = super().clean_name()
        if name_taken(self.instance.league, name, exclude_pk=self.instance.pk):
            raise forms.ValidationError(f"This league already has a document called {name}.")
        return name

    def save(self, commit=True):
        instance = self.instance
        previous_hand_in = self._previous_hand_in
        unchanged_blocks = _question_shape(self.cleaned_data["blocks_json"]) == _question_shape(
            instance.blocks
        )
        zone = self.cleaned_data.get("deadline_zone")
        if zone:
            instance.deadline_zone = stored_zone(zone, self._tournament)
        saved = super().save(commit=False)
        # A changed hand-in mode with the questions left alone swaps in that mode's questions.
        if previous_hand_in and previous_hand_in != saved.hand_in and unchanged_blocks:
            saved.blocks = default_blocks(saved.hand_in, saved.name)
        if commit:
            saved.save()
        return saved


class TeamDocumentForm(forms.ModelForm):
    """Single-row host edit of one team's document-submission access
    (the Teams tab of ``documents.hub``)."""

    class Meta:
        model = Submission
        fields = ["enabled", "public", "deadline", "penalty_percent"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["deadline"].required = False
        localize_datetime_fields(self, tournament, "deadline")


class DocumentFileUploadForm(forms.Form):
    """Validates one file-type document question's upload against the
    per-type extension+size allowlist: picture <=5MB image/*, movie <=500MB video/mp4,
    pdf <=20MB application/pdf, zip <=50MB application/zip.

    Byte caps are class attributes, not a nested dict, so a test can shrink
    one type's cap via monkeypatch without fabricating an oversized upload
    -- mirrors ``inspection.photos.ROBOT_PHOTO_MAX_BYTES``.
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

    def limits(self):
        """``(max_bytes, extensions)`` this question accepts: what the page shows and checks
        before the upload starts."""
        max_bytes, extensions, _content_type_ok = self._rules()
        return max_bytes, sorted(extensions)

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

    MAX_IMAGE_BYTES = DocumentFileUploadForm.MAX_PICTURE_BYTES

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


class DocumentTypeForm(_SettingsForm):
    """Edit a template of the library (site or tournament copy): the document settings page's
    fields and block builder, plus who the template is for and its year. It has no tournament, so
    its deadline zone can also stay unset (the zone of the tournament a document is added in).
    The rubric is saved with it, from the editor's Rubric tab."""

    FORMATS_ATTR = "formats"
    ORDER = (*_ORDER_TO_ZONE, *_ORDER_AFTER_DEADLINE, "audience", "year")

    class Meta(_SettingsForm.Meta):
        model = DocumentType
        fields = (*_SettingsForm.Meta.fields, "deadline_zone", "audience", "year")
        widgets = {**_SettingsForm.Meta.widgets, "audience": PickList(single=True, label="For")}

    def __init__(self, *args, sports=None, **kwargs):
        """``sports``: the league types the caller may file a template under (None = every one,
        and Everyone). The list is Everyone first, then the sports in the sidebar's order."""
        super().__init__(*args, **kwargs)
        self.fields["audience"].choices = audience_choices(sports)
        self.fields["audience"].required = False
        self.fields["deadline_zone"].choices = [
            ("", "Not set (the tournament's zone)"),
            AOE_CHOICE,
            *zone_regions(),
        ]

    def _store_unscored(self, unscored):
        self.instance.unscored = unscored

    def _is_unscored(self):
        return self.instance.unscored
