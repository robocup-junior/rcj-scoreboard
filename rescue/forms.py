"""Forms for Rescue-specific tournament workflows."""

import copy
import datetime
import json
from contextlib import suppress

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy

from core.concurrency import ModelForm, Stale, TokenFormMixin
from core.csv_io import JSON_NUL_ERROR, ParsedImport, contains_nul, decode_upload
from core.forms.datetime import localize_datetime_fields
from core.models import Field, Stage, Team
from core.numbering import order_choices_naturally
from core.web.widgets import PickList
from rescue.constants import (
    RESCUE_LEAGUE_TYPE_CHOICES,
    RESCUE_LEAGUE_TYPE_ENTRY,
    RESCUE_LEAGUE_TYPE_STANDARD,
    RESCUE_STAGE_TYPE_CHOICES,
)
from rescue.elements import embed
from rescue.elements.schema import role_tiles
from rescue.judge.models import RunSignature
from rescue.maps import format as map_format
from rescue.maps import model as map_model
from rescue.maps.format import MapFormatError
from rescue.models import (
    MAP_STAGE_TYPES,
    ROUND_MINUTES,
    RUN_STAGE_TYPES,
    RescueMap,
    RescuePublishing,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)
from rescue.run_writes import (
    CLEARING_STATUSES,
    change_team,
    clear_no_show,
    is_submitted,
    plan_status,
    set_no_show,
    status_change,
)
from rescue.schedule_generator import (
    SCHEDULE_MODE_FIXED_MAP,
    SCHEDULE_MODE_SCRAMBLED,
    fields_change_maps,
)


class RescueStageForm(ModelForm):
    """Create a Rescue-owned stage without soccer fixture configuration."""

    stage_type = forms.ChoiceField(
        choices=RESCUE_STAGE_TYPE_CHOICES, widget=PickList(single=True, label="Stage type")
    )

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]


class RescueStageStatusForm(ModelForm):
    """A Rescue stage's status (Draft, Open, Complete), set on its stage page.

    Rescue still reads ``Stage.status``: teams and the public never see a draft stage's runs.
    """

    class Meta:
        model = Stage
        fields = ["status"]
        widgets = {"status": PickList(single=True, label="Status")}


def check_attrs(kind, minimum=None, message="", *, required=True, maximum=None) -> dict:
    """The widget attributes of a rule of ``static/js/form_checks.js`` (checked in the browser
    before posting; the form's own validation stays the authority)."""
    attrs = {"data-check": kind, "data-check-message": message}
    if minimum is not None:
        attrs["data-check-min"] = str(minimum)
    if maximum is not None:
        attrs["data-check-max"] = str(maximum)
    if required:
        attrs["data-check-required"] = ""
    return attrs


def whole_number(message, *, min_value, max_value=None, **kwargs) -> forms.IntegerField:
    """An integer field whose bounds are written once: the browser check, the field's own
    validation and its error all say ``message`` (without the script the post comes back with
    the same words)."""
    field = forms.IntegerField(
        min_value=min_value,
        max_value=max_value,
        error_messages={key: message for key in ("invalid", "min_value", "max_value", "required")},
        **kwargs,
    )
    field.widget.attrs.update(
        check_attrs("min", min_value, message, maximum=max_value, required=field.required)
    )
    return field


def minutes_message(what, low, high=None) -> str:
    """ "Enter <what> as a whole number of minutes, 1 to 480." (or "0 or more")."""
    span = f"{low} to {high}" if high is not None else f"{low} or more"
    return f"Enter {what} as a whole number of minutes, {span}."


ROUND_LENGTH_MESSAGE = minutes_message("the run length", *ROUND_MINUTES)


class RescueRoundForm(ModelForm):
    """Rename a round of a stage or change its run length (the Runs page's Rounds card)."""

    slot_minutes = whole_number(
        ROUND_LENGTH_MESSAGE, min_value=ROUND_MINUTES[0], max_value=ROUND_MINUTES[1]
    )

    class Meta:
        model = RescueRound
        fields = ["name", "slot_minutes"]
        widgets = {
            "name": forms.TextInput(attrs=check_attrs("filled", message="Enter the round's name."))
        }

    def clean_name(self):
        name = self.cleaned_data["name"]
        taken = RescueRound.objects.filter(stage_id=self.instance.stage_id, name=name)
        if taken.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(f'Round "{name}" already exists in this stage.')
        return name


class RescueRoundsForm(forms.Form):
    """Add ``count`` rounds of one run length to a stage, named on from its highest "R<n>"."""

    count = whole_number(
        "Add 1 to 20 rounds: enter a whole number in that range.",
        min_value=1,
        max_value=20,
        initial=3,
        label="Rounds",
    )
    slot_minutes = whole_number(
        ROUND_LENGTH_MESSAGE,
        min_value=ROUND_MINUTES[0],
        max_value=ROUND_MINUTES[1],
        initial=12,
        label="Run length (minutes)",
    )

    def save(self, stage) -> list[RescueRound]:
        names = stage.rescue_rounds.values_list("name", flat=True)
        last = max((int(n[1:]) for n in names if n[:1] == "R" and n[1:].isdigit()), default=0)
        return [
            RescueRound.objects.create(
                stage=stage, name=f"R{last + i}", slot_minutes=self.cleaned_data["slot_minutes"]
            )
            for i in range(1, self.cleaned_data["count"] + 1)
        ]


class RescueMapCreateForm(ModelForm):
    """Name a brand-new map. Creation is deliberately bound to the Map
    Editor: this form only exists so 'Create a new map' can mint a row and
    redirect straight into the editor, never a standalone map form."""

    class Meta:
        model = RescueMap
        fields = ["name"]

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage = stage

    def save(self, commit=True):
        self.instance.stage = self.stage
        return super().save(commit=commit)


class _MapEditorForm(ModelForm):
    """Save what a map builder posts: ``definition_json``, the ``rcj-rescue-map`` document the
    builder holds, with the size and name of the form's own fields on top."""

    token_extra_fields = ("definition", "course_check", "is_finished")

    def token_values(self, obj):
        values = super().token_values(obj)
        with suppress(MapFormatError):  # a stored definition that is no map is compared whole
            values["definition"] = embed.without_untouched_types(
                map_format.read(values["definition"])
            )
        return values

    def _document(self, cleaned) -> dict:
        """What the builder posted as a map document; a post with none keeps the stored map."""
        return cleaned["definition_json"] or map_model.load(self.instance)

    definition_json = forms.CharField(
        required=False, widget=forms.HiddenInput(attrs={"data-map-definition-input": "true"})
    )
    league_type = forms.ChoiceField(
        choices=RESCUE_LEAGUE_TYPE_CHOICES,
        initial=RESCUE_LEAGUE_TYPE_STANDARD,
        widget=PickList(
            single=True,
            label=gettext_lazy("League type"),
            option_attrs={"data-map-league-type": "true"},
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        existing = self.instance.definition if self.instance.pk else {}
        if isinstance(existing, dict) and existing.get("league_type"):
            self.fields["league_type"].initial = existing["league_type"]
        elif self.instance.stage_id and self._league_is_entry():  # a new map: its league's type
            self.fields["league_type"].initial = RESCUE_LEAGUE_TYPE_ENTRY

    def _league_is_entry(self) -> bool:
        config = getattr(self.instance.stage.league, "rescue_config", None)
        return bool(config) and config.subleague.endswith("_entry")

    def clean_definition_json(self):
        raw = self.cleaned_data.get("definition_json") or "{}"
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError("Map data is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise forms.ValidationError("Map data must be a JSON object.")
        return data

    def _take_size(self, document) -> None:
        """The row's size columns follow the document's size (the builder has no size fields)."""
        size = document["size"]
        self.instance.width, self.instance.length, self.instance.height = (
            size["width"],
            size["length"],
            size["floors"],
        )

    def save(self, commit=True):
        self.instance.definition = self.cleaned_data.get("definition_json", {})
        return super().save(commit=commit)

    def _clean_document(self, cleaned, league: str, required: tuple[str, ...], **extra):
        if "definition_json" not in cleaned or any(f not in cleaned for f in required):
            return None
        try:
            document = map_format.read(
                {
                    **self._document(cleaned),
                    "league": league,
                    "name": cleaned["name"],
                    "finished": False,
                    "league_type": cleaned["league_type"],
                    **extra,
                }
            )
            document = embed.up_to_date(
                document, self.instance.stage, stored=map_model.load(self.instance)
            )
        except MapFormatError as exc:
            self.add_error("definition_json", str(exc))
            return None
        return document


class RescueMapEditorForm(_MapEditorForm):
    """Save the Line builder's map document. The form's own fields (name, league type, live and dead
    victims) are authoritative and replace the document's; the size is the document's (the row's width,
    length and height follow it); the path summary (how many
    passages, the stretch the evacuation zone's lack of progress counts) is worked out from the
    route. The document embeds its element types."""

    class Meta:
        model = RescueMap
        fields = [
            "name",
            "live_victims",
            "dead_victims",
        ]
        widgets = {
            "live_victims": forms.NumberInput(attrs={"data-map-live-victims": "true", "min": 0}),
            "dead_victims": forms.NumberInput(attrs={"data-map-dead-victims": "true", "min": 0}),
        }

    def clean(self):
        cleaned = super().clean()
        document = self._clean_document(
            cleaned,
            "line",
            ("name", "live_victims", "dead_victims", "league_type"),
            victims={
                "live": cleaned.get("live_victims"),
                "dead": cleaned.get("dead_victims"),
            },
        )
        if document is not None:
            cleaned["definition_json"] = document
            self._take_size(document)
        return cleaned


def read_map_upload(upload) -> dict:
    """The map document in an uploaded file, or a ``ValidationError`` naming the first problem;
    NUL is refused like in the CSV imports."""
    text = decode_upload(upload, nul_error=JSON_NUL_ERROR)
    if isinstance(text, ParsedImport):
        raise forms.ValidationError(" ".join(text.file_errors))
    try:
        data = json.loads(text) if len(text) <= map_format.MAX_BYTES else None
    except (ValueError, RecursionError) as exc:  # RecursionError: nested too deeply
        raise forms.ValidationError("This file is not a map file: it is not valid JSON.") from exc
    if data is None:
        raise forms.ValidationError("This map file is too large to read.")
    # A "\u0000" escape decodes to the NUL the raw-text check already refuses.
    if contains_nul(data):
        raise forms.ValidationError(JSON_NUL_ERROR)
    try:
        return map_format.read(data)
    except MapFormatError as exc:
        raise forms.ValidationError(str(exc)) from exc


class RescueMapImportForm(TokenFormMixin, forms.Form):
    """Import a map file (``rcj-rescue-map``, the format the Export button writes) into a map of
    the same league."""

    token_required = False
    use_version = False
    token_extra_fields = (
        *_MapEditorForm.token_extra_fields,
        "name",
        "live_victims",
        "dead_victims",
    )
    file = forms.FileField()

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)

    def clean_file(self):
        doc = read_map_upload(self.cleaned_data["file"])
        league = self.instance.stage.stage_type if self.instance is not None else doc["league"]
        if doc["league"] != league:
            raise forms.ValidationError(f"This is a {doc['league']} map; this stage is {league}.")
        return doc


class RescueMazeMapEditorForm(_MapEditorForm):
    """Save the Maze builder's map document (``definition_json``, an ``rcj-rescue-map`` document).

    The form's own fields (name, league type) are authoritative and replace the document's; the
    size is the document's (the row's width, length and height follow it). Maze maps don't use the Line-only live/dead victim capsule columns:
    victims are elements of the document, so those columns stay at their unused model defaults."""

    class Meta:
        model = RescueMap
        fields = ["name"]

    def clean(self):
        cleaned = super().clean()
        document = self._clean_document(cleaned, "maze", ("name", "league_type"))
        if document is None:
            return cleaned
        if not role_tiles(document, "start"):
            raise forms.ValidationError("Set a starting tile before saving.")
        cleaned["definition_json"] = document
        self._take_size(document)
        return cleaned


class RescueRunForm(TokenFormMixin, forms.ModelForm):
    """A run's result and its round, team and normalization group, from the Runs page. Its
    time, field, map and judge are set on the run page (``rescue.run_page``), which runs the
    calendar's move check; bulk scheduling goes through the schedule generator
    (``RescueScheduleGeneratorForm``)."""

    token_field = "version"

    def version_conflict(self, current):
        return f"{Stale(current)} Current result: {current.get_status_display()}, score {current.score}."

    class Meta:
        model = RescueRun
        fields = [
            "round",
            "team",
            "normalization_group",
            "status",
            "score",
            "time_seconds",
            "adjustment",
            "comment",
        ]
        widgets = {
            "round": PickList(single=True, rows=6, label="Round"),
            "team": PickList(single=True, rows=8, label="Team"),
            "status": PickList(single=True, label="Status"),
            "comment": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage = stage
        if stage.stage_type not in RUN_STAGE_TYPES:
            raise ValidationError("Runs are only available for Rescue Line/Maze/Simulation stages.")
        self.fields["round"].queryset = stage.rescue_rounds.all()
        self.fields["round"].required = False
        self.fields["team"].queryset = stage.league.teams.order_by("name")
        self.fields["team"].required = False
        # A radio list drops ModelChoiceField's empty_label unless the model field is blank.
        self.fields["round"].empty_label = "No round"
        self.fields["team"].empty_label = "No team yet"
        order_choices_naturally(self.fields["round"])

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        if status == RescueRun.Status.NO_SHOW:
            # A team that did not come has no result, whatever the form carried.
            cleaned["score"] = cleaned["time_seconds"] = 0
        elif self.instance.status == RescueRun.Status.NO_SHOW and (
            "time_seconds" not in self.changed_data
        ):
            # The no-show's time is the run limit, not a result of its own: leaving the no-show
            # starts from none.
            cleaned["time_seconds"] = 0
        has_result = cleaned.get("score") or cleaned.get("time_seconds")
        moved = status and "status" in self.changed_data
        if moved:
            # The same rules as the bulk "Set status" (``rescue.run_writes.plan_status``), seen
            # with the result the form carries.
            probe = copy.copy(self.instance)  # not yet updated by the form: still the old run
            probe.score, probe.time_seconds = (
                cleaned.get("score") or 0,
                cleaned.get("time_seconds") or 0,
            )
            if probe.status == RescueRun.Status.NO_SHOW and "time_seconds" in self.changed_data:
                probe.judge_log = {}  # a typed time is a result: a wrong No show, a run of 0
            refusal, _wipes = plan_status(probe, status)
            if refusal:
                self.add_error("status", refusal[:1].upper() + refusal[1:] + ".")
            elif status in CLEARING_STATUSES and has_result:
                self.add_error(
                    "status",
                    "A run with a score or time is played: choose Running, Scored or Signed "
                    "(a run not started has no result), or clear the score and time.",
                )
        elif status in RescueRun.UNPLAYED_STATUSES and has_result:
            cleaned["status"] = RescueRun.status_for_result(
                status, cleaned.get("score"), cleaned.get("time_seconds")
            )
        return cleaned

    def save(self, commit=True):
        self.instance.stage = self.stage
        if "status" in self.changed_data:
            # Leave the data consistent for the state moved to, as the bulk action does (a result
            # cleared in the form but not the raw score or judge log, the no-show marker).
            # A score cleared to have the run judged again is not one to keep.
            if (
                self.stage.stage_type in MAP_STAGE_TYPES
                and self.initial.get("status") == RescueRun.Status.SCORED
                and self.instance.status == RescueRun.Status.RUNNING
                and (self.instance.score or self.instance.time_seconds)
            ):
                _keep_typed_score(self.stage, self.instance)
            status_change(self.instance, self.instance.status, save=False)
        elif self.instance.status == RescueRun.Status.NO_SHOW:
            set_no_show(self.instance, save=False)  # ``clean`` has already zeroed the score
        else:
            clear_no_show(self.instance)
        if self.instance.pk and "team" in self.changed_data and not is_submitted(self.instance):
            change_team(self.instance)
        # The captain signed for the score that stood then; a new one needs their answer again.
        if (
            self.instance.pk
            and not is_submitted(self.instance)
            and {"score", "time_seconds", "adjustment"} & set(self.changed_data)
        ):
            RunSignature.withdraw(
                self.instance,
                "The score was changed on the run page",
                role=RunSignature.Role.CAPTAIN,
            )
        return super().save(commit=commit)


def _keep_typed_score(stage, run) -> None:
    """A Scored run staff move back to Running keeps its typed score on the judge pages."""
    from rescue.judge import bundle, flow
    from rescue.rules.service import NoRuleSet

    try:
        flow_inputs = bundle.flow_inputs(stage)
    except NoRuleSet:
        return
    if flow.typed_score(run, flow_inputs):
        run.judge_log = {**(run.judge_log or {}), "hand_scored": True}


#: Schedule-mode choices for the generator (the names are the source CMS's, ``games_bulk.js``):
#: "scrambled" moves the teams over the fields and maps so every team plays every map once;
#: "fixedMap" pins one map/normalization group to the whole round across every field.
SCHEDULE_MODE_CHOICES = [
    (SCHEDULE_MODE_SCRAMBLED, "Scrambled / Rotating Normalization Groups"),
    (SCHEDULE_MODE_FIXED_MAP, "Fixed Map / Fixed Normalization Group"),
]


class RescueRankingConfigForm(ModelForm):
    """How a stage counts a team's runs (best N, sum or normalized mean): the Ranking page's
    Runs tab. See ``rescue.models.RescueRankingConfig``."""

    def __init__(self, *args, published=None, **kwargs):
        self.published = published
        super().__init__(*args, **kwargs)

    def token_values(self, obj):
        from rescue.models import RescuePublishedRound

        published = self.published
        if published is None:
            published = RescuePublishedRound.objects.filter(stage=obj.stage).values_list(
                "round_id", flat=True
            )
        return {**super().token_values(obj), "published_rounds": sorted(published)}

    class Meta:
        model = RescueRankingConfig
        fields = ["count_mode", "best_n"]
        widgets = {
            "count_mode": PickList(single=True, label="Runs count as"),
            "best_n": forms.NumberInput(attrs={"min": 1}),
        }


class RescuePublishingForm(ModelForm):
    """How the public sees a league's published rounds (score display, rerun rule): the top of
    the Ranking page's Runs tab card. See ``rescue.models.RescuePublishing``."""

    class Meta:
        model = RescuePublishing
        fields = ["score_display", "rerun_rule"]
        widgets = {
            "score_display": PickList(single=True, label="Scores shown as"),
            "rerun_rule": PickList(single=True, label="Several runs in one round"),
        }


class RescueScheduleGeneratorForm(forms.Form):
    """Configuration for the bulk schedule generator (the Runs page's Generate tab). Each round
    brings its own run length; every selected field gets runs. ``judges`` (optional, people
    holding the Rescue judge role) are seated one per field, in turn."""

    teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        widget=PickList(rows=8, noun="teams selected", select_all=True),
    )
    rounds = forms.ModelMultipleChoiceField(
        queryset=RescueRound.objects.none(),
        widget=PickList(rows=6, noun="rounds selected", select_all=True),
    )
    fields_ = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        label="Fields",
        widget=PickList(rows=6, noun="fields selected", select_all=True),
    )
    maps = forms.ModelMultipleChoiceField(
        queryset=RescueMap.objects.none(),
        required=False,
        widget=PickList(rows=6, noun="maps selected", select_all=True),
    )
    judges = forms.MultipleChoiceField(
        required=False,
        widget=PickList(rows=6, noun="judges selected"),
        help_text="Optional. Each field gets one of them, in turn; change it per run afterwards.",
    )
    break_minutes = whole_number(
        minutes_message("the break", 0),
        min_value=0,
        initial=15,
        label="Break / setup time between rounds (minutes)",
        help_text="Time before the next round starts: the break and the setup of the next round.",
    )
    map_change_minutes = whole_number(
        minutes_message("the time", 0) + " Or leave it empty.",
        min_value=0,
        required=False,
        label="Time to change a field's map (minutes)",
        help_text=(
            "Time needed to rebuild a field for another map before runs on it can start. Empty: "
            "0, only the break between rounds."
        ),
    )
    #: Read and shown in the tournament's timezone (see ``__init__``).
    start_time = forms.DateTimeField(label="First run")
    schedule_mode = forms.ChoiceField(
        choices=SCHEDULE_MODE_CHOICES,
        initial=SCHEDULE_MODE_SCRAMBLED,
        label="Mode",
        widget=PickList(single=True, label="Mode"),
    )

    def __init__(self, *args, stage, judges=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage = stage
        tournament = stage.league.tournament
        localize_datetime_fields(self, tournament, "start_time")
        # The browser's checks (static/js/form_checks.js); the picks are marked in the template.
        self.fields["start_time"].widget.attrs.update(
            check_attrs("filled", message="Enter when the first run starts.")
        )

        self.fields["teams"].queryset = stage.league.teams.order_by("name")
        self.fields["rounds"].queryset = stage.rescue_rounds.all()
        # Like auto-place, the generator never uses a test field.
        self.fields["fields_"].queryset = Field.usable_by(stage.league).filter(is_test=False)
        self.fields["rounds"].label_from_instance = lambda obj: (
            f"{obj.name} · {obj.slot_minutes} min"
        )
        self.fields["maps"].queryset = stage.rescue_maps.all()
        # Every option is of this one stage: the map's name is enough.
        self.fields["maps"].label_from_instance = lambda obj: obj.name
        for name in ("rounds", "fields_", "maps"):
            order_choices_naturally(self.fields[name])
        self.fields["judges"].choices = sorted(
            (judges or {}).items(), key=lambda c: c[1].casefold()
        )
        for name in ("teams", "rounds", "fields_", "maps"):
            self.fields[name].initial = list(
                self.fields[name].queryset.values_list("pk", flat=True)
            )
        # First run: the first day at the league's (else the tournament's) daily start time.
        window = stage.league.time_window()
        self.fields["start_time"].initial = datetime.datetime.combine(
            tournament.start_date,
            window.starts_at if window else datetime.time(9),
            tzinfo=self.fields["start_time"].tournament_timezone,
        )

    @property
    def asks_map_change(self) -> bool:
        """Whether the map change time is shown: a map stage where a field changes its map between
        rounds (``schedule_generator.fields_change_maps``, by the mode and the picked fields and
        maps; the page's script follows the lists)."""
        if self.stage.stage_type not in MAP_STAGE_TYPES:
            return False
        picked = {
            name: (self.data.getlist(name) if self.is_bound else self.fields[name].initial)
            for name in ("fields_", "maps")
        }
        mode = (
            self.data.get("schedule_mode")
            if self.is_bound
            else self.fields["schedule_mode"].initial
        )
        return fields_change_maps(len(picked["fields_"]), len(picked["maps"]), mode)

    def clean(self):
        cleaned = super().clean()
        # Empty, or not asked (nothing changes map): 0, the break alone.
        if not self.asks_map_change or cleaned.get("map_change_minutes") is None:
            cleaned["map_change_minutes"] = 0
        rounds = cleaned.get("rounds")
        maps = cleaned.get("maps")
        if self.stage.stage_type in MAP_STAGE_TYPES and rounds is not None and maps is not None:
            if not maps:
                self.add_error("maps", "Select at least one map.")
            elif len(rounds) != len(maps):
                self.add_error(
                    "rounds", "Number of selected rounds must match number of selected maps."
                )
        return cleaned


class RescueCsvImportForm(forms.Form):
    """Upload a filled-in schedule CSV template (the Runs page's Import CSV tab)."""

    file = forms.FileField()
