"""Forms for documents: the editor, a team's access row, the Cabinet picker upload and templates."""

import json

from django import forms
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.forms import PICTURE_EXTENSIONS
from core.forms.datetime import localize_datetime_fields
from core.models import Team, tournament_tz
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
    DEFAULT_MAX_FILE_MB,
    Document,
    DocumentType,
    Reviewer,
    Submission,
    validate_blocks_shape,
)


class ReviewAssignmentForm(forms.Form):
    """Assign reviewers to a whole document on the Reviewers tab
    (``documents.reviewers.AssignmentActions``): every ticked reviewer for every ticked team.
    ``team`` with none ticked means "every team in the league" (``ReviewAssignment.team``
    nullable). Saving writes one grant per rubric section."""

    reviewer = forms.ModelMultipleChoiceField(
        queryset=Reviewer.objects.none(),
        widget=PickList(rows=6, noun=pgettext_lazy("after a number", "reviewers selected")),
        label=_("Reviewers"),
    )
    team = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=PickList(rows=6, noun=pgettext_lazy("after a number", "teams selected")),
        label=_("Teams"),
        help_text=_("None ticked: every team."),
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

    file = forms.FileField(label=_("File"))

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_FILE_BYTES:
            raise forms.ValidationError(
                gettext("File is too large (max %(size)s MB).")
                % {"size": self.MAX_FILE_BYTES // (1024 * 1024)}
            )
        return upload


#: The editor's fields in order up to the deadline zone and after the deadline: the same on a
#: document and a template; a document puts its deadline between them, a template adds ``For``
#: and ``Year`` at the end.
_ORDER_TO_ZONE = (
    "name",
    "description",
    "requirement",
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
    from core.web.sport_tabs import audience_choices as _audience_choices

    return _audience_choices(sports)


def name_taken(league, name, *, exclude_pk=None):
    """Whether ``league`` already has a document called ``name`` (any case)."""
    qs = Document.objects.filter(league=league, name__iexact=name)
    return qs.exclude(pk=exclude_pk).exists() if exclude_pk else qs.exists()


class _SettingsForm(ModelForm):
    """The settings a document and a template share: the same fields, labels, help texts, order
    and checks. ``blocks_json`` is the question tree: the visual builder
    (``static/js/document_builder.js``) fills it, or the host edits the raw JSON; either path is
    checked by ``validate_blocks_shape``. A subclass says how the unscored flag is stored
    (``_store_unscored``, ``_is_unscored``), its field ``ORDER`` and the deadline zone choices."""

    token_extra_fields = ("blocks", "scoring", "rubric")
    ORDER = ()

    class Meta:
        fields = (
            "requirement",
            "late_policy",
            "late_penalty_percent",
            "counts_toward_ranking",
            "max_length",
        )
        labels = {
            "requirement": _("Requirement"),
            "late_policy": _("Late policy"),
            "late_penalty_percent": _("Late penalty percent"),
            "counts_toward_ranking": _("Counts toward ranking"),
            "max_length": _("Max total length"),
            "default_deadline": _("Default deadline"),
            "audience": _("For"),
            "year": _("Year"),
        }
        widgets = {
            "requirement": PickList(single=True, label=_("Requirement")),
            "late_policy": PickList(single=True, label=_("Late policy")),
        }

    name = forms.CharField(
        max_length=120,
        label=_("Name"),
        help_text=_("What teams and organizers see for this document."),
    )
    description = forms.CharField(
        required=False,
        label=_("Description"),
        widget=forms.Textarea(attrs={"rows": 6, "data-rich-text": "1"}),
        help_text=_("What teams read above the upload box."),
    )
    deadline_zone = forms.ChoiceField(
        label=_("Deadline zone"),
        required=False,
        choices=[AOE_CHOICE],
        initial=AOE_VALUE,
        widget=PickList(single=True, rows=8, label=_("Deadline zone")),
        help_text=_(
            "The deadline is read in this zone. Anywhere on Earth is the last place where the "
            "day ends: 23:59 there is met by every team while it is still that day somewhere."
        ),
    )
    unscored = forms.BooleanField(
        required=False,
        label=_("Unscored submission"),
        help_text=_(
            "Collected and reviewed, but gives no number and is left out of the ranking and "
            "its total. The page only shows whether it was reviewed."
        ),
    )
    blocks_json = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 20, "class": "font-monospace", "spellcheck": "false"}),
        label=_("Blocks (JSON)"),
        # Not on the page: the block builder has its own hint.
        help_text=(
            'A JSON array of blocks: [{"block_id": "...", "title": "...", '
            '"questions": [{"question_id": "...", "type": "input|choice|'
            'scale|file|url|explanationOnly", "title": "...", "required": true, '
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
        self.fields["unscored"].initial = self._is_unscored()
        self.fields["blocks_json"].initial = json.dumps(instance.blocks, indent=2)
        self.fields["counts_toward_ranking"].help_text = gettext(
            "Ignored while the submission is unscored."
        )
        self.fields["max_length"].help_text = gettext(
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
            raise forms.ValidationError(gettext("Give it a name."))
        return name

    def clean_description(self):
        return sanitize_host_html(self.cleaned_data.get("description") or "")

    def clean_blocks_json(self):
        raw = (self.cleaned_data.get("blocks_json") or "").strip() or "[]"
        try:
            blocks = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(
                gettext("Invalid JSON: %(error)s") % {"error": exc}
            ) from exc
        errors = validate_blocks_shape(blocks)
        if errors:
            raise forms.ValidationError(errors)
        return blocks

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("unscored"):
            cleaned["counts_toward_ranking"] = False
        return cleaned

    def save(self, commit=True):
        instance = self.instance
        cleaned = self.cleaned_data
        instance.name = cleaned["name"]
        instance.description = cleaned["description"]
        instance.blocks = cleaned["blocks_json"]
        self._store_unscored(bool(cleaned["unscored"]))
        return super().save(commit=commit)


class DocumentForm(_SettingsForm):
    """Host-facing settings of one document: what teams see, how it is handed in, its deadline,
    scoring and question tree. Besides the shared settings it has the deadline (read in the zone
    chosen, defaulting to AoE for a document with none yet), a name unique in the league, and a
    Cabinet picker on the description."""

    ORDER = (*_ORDER_TO_ZONE, "default_deadline", *_ORDER_AFTER_DEADLINE)

    class Meta(_SettingsForm.Meta):
        model = Document
        fields = (*_SettingsForm.Meta.fields, "default_deadline")

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self._tournament = tournament
        instance = self.instance
        self.fields["default_deadline"].required = False
        localize_datetime_fields(self, tournament, "default_deadline")
        self.fields["name"].help_text += " " + gettext("Unique within the league.")
        self.fields["description"].widget.attrs["data-cabinet-picker"] = "1"
        self.fields["description"].help_text += " " + gettext("Attach a file from the Cabinet.")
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
            self.fields["default_deadline"].help_text = gettext("Time zone: %(zone)s.") % {
                "zone": label
            }

    def token_values(self, obj):
        from documents.rubric import rubric_seed

        return {**super().token_values(obj), "rubric": rubric_seed(obj.review_blocks.all())}

    def _store_unscored(self, unscored):
        scoring = dict(self.instance.scoring or {})
        scoring["unscored"] = unscored
        self.instance.scoring = scoring

    def _is_unscored(self):
        return self.instance.is_unscored

    def clean_name(self):
        name = super().clean_name()
        if name_taken(self.instance.league, name, exclude_pk=self.instance.pk):
            raise forms.ValidationError(
                gettext("This league already has a document called %(name)s.") % {"name": name}
            )
        return name

    def save(self, commit=True):
        instance = self.instance
        zone = self.cleaned_data.get("deadline_zone")
        if zone:
            instance.deadline_zone = stored_zone(zone, self._tournament)
        saved = super().save(commit=False)
        if commit:
            saved.save()
        return saved


class TeamDocumentForm(ModelForm):
    """Single-row host edit of one team's document-submission access
    (the Teams tab of ``documents.hub``)."""

    class Meta:
        model = Submission
        fields = ["enabled", "public", "deadline", "penalty_percent"]
        labels = {
            "enabled": _("Enabled"),
            "public": _("Public"),
            "deadline": _("Deadline"),
            "penalty_percent": _("Penalty percent"),
        }

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["deadline"].required = False
        localize_datetime_fields(self, tournament, "deadline")


def format_names(extensions) -> str:
    """``extensions`` as a person reads them: "JPG, PDF"."""
    return ", ".join(extension.lstrip(".").upper() for extension in sorted(extensions))


class DocumentFileUploadForm(forms.Form):
    """Validates one upload to a ``file`` question against what the question allows: its
    extensions (``formats``) and its size (``max_file_mb``, ``DEFAULT_MAX_FILE_MB`` when unset)."""

    file = forms.FileField()

    def __init__(self, *args, question, **kwargs):
        super().__init__(*args, **kwargs)
        # jpg and jpeg are one format to a team.
        formats = {f.lower().lstrip(".") for f in question.get("formats") or []}
        if formats & {"jpg", "jpeg"}:
            formats |= {"jpg", "jpeg"}
        self.extensions = sorted(f".{f}" for f in formats)
        self.max_bytes = (question.get("max_file_mb") or DEFAULT_MAX_FILE_MB) * 1024 * 1024

    def limits(self):
        """``(max_bytes, extensions)`` this question accepts: what the page shows and checks
        before the upload starts."""
        return self.max_bytes, self.extensions

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.max_bytes:
            raise forms.ValidationError(
                gettext("File is too large (max %(size)s MB).")
                % {"size": self.max_bytes // (1024 * 1024)}
            )
        if not (upload.name or "").lower().endswith(tuple(self.extensions)):
            raise forms.ValidationError(
                gettext(
                    "Invalid file extension for this question (expected one of %(extensions)s)."
                )
                % {"extensions": format_names(self.extensions)}
            )
        return upload


class AnswerImageUploadForm(forms.Form):
    """Validates one inline image dropped/pasted/uploaded into a rich-text
    ``input``-answer's Quill editor (``AnswerImageUploadView``).
    Pictures only, up to 5 MB."""

    MAX_IMAGE_BYTES = 5 * 1024 * 1024

    file = forms.ImageField()

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_IMAGE_BYTES:
            raise forms.ValidationError(
                gettext("Image is too large (max %(size)s MB).")
                % {"size": self.MAX_IMAGE_BYTES // (1024 * 1024)}
            )
        name = (upload.name or "").lower()
        if not any(name.endswith(ext) for ext in PICTURE_EXTENSIONS):
            raise forms.ValidationError(
                gettext("Invalid image extension (expected one of %(extensions)s).")
                % {"extensions": format_names(PICTURE_EXTENSIONS)}
            )
        return upload


class DocumentTypeForm(_SettingsForm):
    """Edit a template of the library (site or tournament copy): the document settings page's
    fields and block builder, plus who the template is for and its year. It has no tournament, so
    its deadline zone can also stay unset (the zone of the tournament a document is added in).
    The rubric is saved with it, from the editor's Rubric tab."""

    ORDER = (*_ORDER_TO_ZONE, *_ORDER_AFTER_DEADLINE, "audience", "year")

    class Meta(_SettingsForm.Meta):
        model = DocumentType
        fields = (*_SettingsForm.Meta.fields, "deadline_zone", "audience", "year")
        widgets = {**_SettingsForm.Meta.widgets, "audience": PickList(single=True, label=_("For"))}

    def __init__(self, *args, sports=None, **kwargs):
        """``sports``: the league types the caller may file a template under (None = every one,
        and Everyone). The list is Everyone first, then the sports in the sidebar's order."""
        super().__init__(*args, **kwargs)
        self.fields["audience"].choices = audience_choices(sports)
        self.fields["audience"].required = False
        self.fields["deadline_zone"].choices = [
            ("", gettext("Not set (the tournament's zone)")),
            AOE_CHOICE,
            *zone_regions(),
        ]

    def _store_unscored(self, unscored):
        self.instance.unscored = unscored

    def _is_unscored(self):
        return self.instance.unscored
