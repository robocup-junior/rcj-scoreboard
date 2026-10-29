"""Forms for Rescue-specific tournament workflows."""

import json
from datetime import datetime, time, timedelta

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.csv_import import JSON_NUL_ERROR, ParsedImport, contains_nul, decode_upload
from core.models import League, Stage, Team, tournament_tz
from rescue.constants import (
    RESCUE_MAZE_COGNITIVE_COLOR_VALUES,
    RESCUE_MAZE_COGNITIVE_RING_COLORS,
    RESCUE_MAZE_COGNITIVE_RING_KEYS,
    RESCUE_MAZE_COGNITIVE_STATUS_BY_TOTAL,
    RESCUE_MAZE_COGNITIVE_STATUS_DUMMY,
    RESCUE_MAZE_LEAGUE_TYPE_CHOICES,
    RESCUE_MAZE_LEAGUE_TYPE_ENTRY,
    RESCUE_MAZE_LEAGUE_TYPE_STANDARD,
    RESCUE_MAZE_VICTIM_EDGES,
    RESCUE_MAZE_VICTIM_TYPES,
    RESCUE_STAGE_TYPE_CHOICES,
)
from rescue.documents import (
    DOCUMENT_FILE_QUESTION_TYPES,
    DocumentConfig,
    DocumentReviewer,
    TeamDocument,
    validate_blocks_shape,
)
from rescue.models import (
    MAP_STAGE_TYPES,
    RUN_STAGE_TYPES,
    RescueField,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)
from rescue.review import ReviewBlock, current_kind
from rescue.schedule_generator import SCHEDULE_MODE_FIXED_MAP, SCHEDULE_MODE_SCRAMBLED
from rescue.surveys import Survey, validate_questions_shape
from rescue.workflow import (
    RunTimeField,
    natural_name_key,
    run_time_limit,
    validate_run_time,
    validate_tournament_date,
)

PICTURE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})

#: ``datetime-local`` widgets post ``2026-07-01T23:59``; the other two are
#: accepted for hand-written/CSV-style input.
DATETIME_LOCAL_INPUT_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]


class TournamentDateTimeField(forms.DateTimeField):
    """A ``datetime-local`` field read and shown in ``self.tz`` instead of
    the process-wide ``TIME_ZONE`` (UTC). Scoped to this field so no global
    timezone activation is needed (that would also shift soccer pages)."""

    def __init__(self, *, tz, **kwargs):
        self.tz = tz
        super().__init__(**kwargs)

    def to_python(self, value):
        with timezone.override(self.tz):
            return super().to_python(value)

    def prepare_value(self, value):
        with timezone.override(self.tz):
            return super().prepare_value(value)


def localize_datetime_fields(form, tournament, *names):
    """Swap each named ``DateTimeField`` of ``form`` for a
    ``TournamentDateTimeField`` in the tournament's timezone (parsing posted
    values and showing initial values there), rendered as a
    ``datetime-local`` input, and label it with the zone."""
    tz = tournament_tz(tournament)
    for name in names:
        old = form.fields[name]
        form.fields[name] = TournamentDateTimeField(
            tz=tz,
            required=old.required,
            label=old.label,
            initial=old.initial,
            widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            input_formats=DATETIME_LOCAL_INPUT_FORMATS,
            help_text=f"Time zone: {tz.key}.",
        )


class RescueStageForm(forms.ModelForm):
    """Create a Rescue-owned stage without soccer fixture configuration."""

    stage_type = forms.ChoiceField(choices=RESCUE_STAGE_TYPE_CHOICES)

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]


class _TournamentNamedForm(forms.ModelForm):
    """Name a tournament-scoped row, rejecting a name already taken in the
    tournament. Subclasses set ``Meta.model`` and the ``noun`` used in the
    error message."""

    noun = ""

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament

    def clean_name(self):
        name = self.cleaned_data["name"]
        exists = (
            self._meta.model.objects.filter(tournament=self.tournament, name=name)
            .exclude(pk=self.instance.pk)
            .exists()
        )
        if exists:
            raise forms.ValidationError(f'{self.noun} "{name}" already exists in this tournament.')
        return name

    def save(self, commit=True):
        self.instance.tournament = self.tournament
        return super().save(commit=commit)


class RescueRoundForm(_TournamentNamedForm):
    """Add a tournament-wide round (e.g. "R1"). Shared by every Rescue
    league/stage in the tournament -- see ``rescue.models.RescueRound``."""

    noun = "Round"

    class Meta:
        model = RescueRound
        fields = ["name", "slot_minutes"]
        labels = {"slot_minutes": "Run length (minutes)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slot_minutes"].required = False

    def clean_slot_minutes(self):
        value = self.cleaned_data.get("slot_minutes")
        return RescueRound._meta.get_field("slot_minutes").default if value is None else value


class RescueBulkNamedForm(forms.Form):
    prefix = forms.CharField(max_length=60, initial="R")
    count = forms.IntegerField(min_value=1, max_value=100, initial=8, label="Number to add")


class RescueFieldForm(_TournamentNamedForm):
    """Add a tournament-wide field/table (e.g. "F1"). Shared by every Rescue
    league/stage in the tournament -- see ``rescue.models.RescueField``."""

    noun = "Field"

    class Meta:
        model = RescueField
        fields = ["name"]


class RescueMapCreateForm(forms.ModelForm):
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


LEGACY_TILE_NAMES = frozenset(
    {"straight", "corner", "t_junction", "cross", "dead_end", "checkpoint", "start", "wall"}
)


def _line_tile_type(payload):
    if isinstance(payload, dict) and payload.get("_id"):
        return {
            "_id": str(payload["_id"]),
            "image": payload.get("image") or "tile-0.png",
            "gaps": payload.get("gaps", 0),
            "intersections": payload.get("intersections", 0),
            "seesaw": payload.get("seesaw", 0),
            "paths": payload.get("paths") if payload.get("paths") is not None else {},
        }
    name = payload if isinstance(payload, str) and payload in LEGACY_TILE_NAMES else "straight"
    return {
        "_id": name,
        "image": name,
        "gaps": 0,
        "intersections": 0,
        "seesaw": 0,
        "paths": {"left": "right", "right": "left"},
    }


def normalize_line_map_definition(data, *, instance=None):
    """Normalize CMS and legacy scoreboard map JSON into the editor contract."""

    if not isinstance(data, dict):
        raise forms.ValidationError("Map data must be a JSON object.")

    width = int(data.get("width") or getattr(instance, "width", 1) or 1)
    length = int(data.get("length") or getattr(instance, "length", 1) or 1)
    height = int(data.get("height") or getattr(instance, "height", 1) or 1)
    duration = int(
        data.get("duration")
        or data.get("duration_seconds")
        or getattr(instance, "duration_seconds", 480)
        or 480
    )
    victims = data.get("victims") if isinstance(data.get("victims"), dict) else {}
    definition = {
        "tileSet": data.get("tileSet") or "5c19d2439590f2d68b15b302",
        "name": data.get("name") or getattr(instance, "name", ""),
        "width": max(width, 1),
        "length": max(length, 1),
        "height": max(height, 1),
        "duration": max(duration, 0),
        "finished": bool(data.get("finished") or data.get("is_finished")),
        "startTile": data.get("startTile")
        if isinstance(data.get("startTile"), dict)
        else {"x": -1, "y": -1, "z": -1},
        "startTile2": data.get("startTile2")
        if isinstance(data.get("startTile2"), dict)
        else {"x": -1, "y": -1, "z": -1},
        "tiles": {},
        "victims": {
            "live": max(int(victims.get("live", getattr(instance, "live_victims", 2) or 0)), 0),
            "dead": max(int(victims.get("dead", getattr(instance, "dead_victims", 1) or 0)), 0),
        },
        "indexCount": max(int(data.get("indexCount") or 0), 0),
        "EvacuationAreaLoPIndex": max(int(data.get("EvacuationAreaLoPIndex") or 0), 0),
    }

    if isinstance(data.get("tiles"), dict):
        for tile_key, raw_tile in data["tiles"].items():
            coords = [int(part) for part in str(tile_key).split(",")]
            if len(coords) != 3 or not isinstance(raw_tile, dict):
                continue
            x, y, z = coords
            items = raw_tile.get("items") if isinstance(raw_tile.get("items"), dict) else {}
            definition["tiles"][f"{x},{y},{z}"] = {
                "x": x,
                "y": y,
                "z": z,
                "rot": int(raw_tile.get("rot") or 0) % 360,
                "tileType": _line_tile_type(raw_tile.get("tileType")),
                "items": {
                    "obstacles": max(int(items.get("obstacles") or 0), 0),
                    "speedbumps": max(int(items.get("speedbumps") or 0), 0),
                    "rampPoints": items.get("rampPoints", False),
                },
                "checkPoint": bool(raw_tile.get("checkPoint")),
                "index": raw_tile.get("index") if isinstance(raw_tile.get("index"), list) else [],
                "next": raw_tile.get("next") if isinstance(raw_tile.get("next"), list) else [],
                "next_dir": raw_tile.get("next_dir")
                if isinstance(raw_tile.get("next_dir"), list)
                else [],
                "levelUp": raw_tile.get("levelUp") or None,
                "levelDown": raw_tile.get("levelDown") or None,
                "evacEntrance": raw_tile.get("evacEntrance", -1),
                "evacExit": raw_tile.get("evacExit", -1),
            }
    elif isinstance(data.get("cells"), dict):
        for cell_key, raw_cell in data["cells"].items():
            coords = [int(part) for part in str(cell_key).split(",")]
            if len(coords) < 2 or not isinstance(raw_cell, dict):
                continue
            x, y = coords[:2]
            z = 0
            tile_name = raw_cell.get("tile") or "straight"
            definition["tiles"][f"{x},{y},{z}"] = {
                "x": x,
                "y": y,
                "z": z,
                "rot": int(raw_cell.get("rot") or 0) % 360,
                "tileType": _line_tile_type(tile_name),
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": tile_name == "checkpoint",
                "index": [],
                "next": [],
                "next_dir": [],
                "levelUp": None,
                "levelDown": None,
                "evacEntrance": -1,
                "evacExit": -1,
            }
            if tile_name == "start":
                definition["startTile"] = {"x": x, "y": y, "z": z}
    return definition


class MapStatusField(forms.BooleanField):
    def __init__(self, **kwargs):
        super().__init__(
            required=False,
            label="Status",
            widget=forms.Select(choices=[("False", "Draft"), ("True", "Ready")]),
            **kwargs,
        )

    def prepare_value(self, value):
        return "True" if value in (True, "True", "on") else "False"


class RescueMapEditorForm(forms.ModelForm):
    """Save CMS-compatible Line editor metadata and tile JSON."""

    is_finished = MapStatusField()

    definition_json = forms.CharField(
        required=False, widget=forms.HiddenInput(attrs={"data-map-definition-input": "true"})
    )

    class Meta:
        model = RescueMap
        fields = [
            "name",
            "width",
            "length",
            "height",
            "duration_seconds",
            "is_finished",
            "live_victims",
            "dead_victims",
        ]
        widgets = {
            "width": forms.NumberInput(attrs={"data-map-width": "true", "min": 1}),
            "length": forms.NumberInput(attrs={"data-map-length": "true", "min": 1}),
            "height": forms.NumberInput(attrs={"data-map-height": "true", "min": 1}),
            "duration_seconds": forms.NumberInput(attrs={"data-map-duration": "true", "min": 0}),
            "live_victims": forms.NumberInput(attrs={"data-map-live-victims": "true", "min": 0}),
            "dead_victims": forms.NumberInput(attrs={"data-map-dead-victims": "true", "min": 0}),
        }

    def clean_definition_json(self):
        raw = self.cleaned_data.get("definition_json") or "{}"
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError("Map data is not valid JSON.") from exc
        return normalize_line_map_definition(data, instance=self.instance)

    def save(self, commit=True):
        definition = self.cleaned_data.get("definition_json", {})
        definition.update(
            {
                "name": self.instance.name,
                "width": self.instance.width,
                "length": self.instance.length,
                "height": self.instance.height,
                "duration": self.instance.duration_seconds,
                "finished": self.instance.is_finished,
                "victims": {
                    "live": self.instance.live_victims,
                    "dead": self.instance.dead_victims,
                },
            }
        )
        self.instance.definition = definition
        return super().save(commit=commit)


def _load_map_json(upload):
    """The decoded map export, or a ``ValidationError``; NUL is refused like in the CSV imports."""
    text = decode_upload(upload, nul_error=JSON_NUL_ERROR)
    if isinstance(text, ParsedImport):
        raise forms.ValidationError(" ".join(text.file_errors))
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as exc:  # RecursionError: nested too deeply
        raise forms.ValidationError("Upload a valid map JSON export.") from exc
    # A "\u0000" escape decodes to the NUL the raw-text check already refuses.
    if contains_nul(data):
        raise forms.ValidationError(JSON_NUL_ERROR)
    return data


class RescueMapImportForm(forms.Form):
    """Import a CMS LineMap JSON export or a legacy scoreboard cells export."""

    file = forms.FileField()

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance

    def clean_file(self):
        upload = self.cleaned_data["file"]
        data = _load_map_json(upload)
        if not isinstance(data, dict) or not ("tiles" in data or "cells" in data):
            raise forms.ValidationError("This file is not a map export.")
        try:
            return normalize_line_map_definition(data, instance=self.instance)
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError("This file is not a valid Line map export.") from exc


MAZE_TILE_FLAGS = ("checkpoint", "black", "speedbump", "blue", "red", "ramp", "steps")


def _maze_victim(value):
    return value if value in RESCUE_MAZE_VICTIM_TYPES else "None"


def _maze_cognitive_rings(raw_rings):
    raw_rings = raw_rings if isinstance(raw_rings, dict) else {}
    return {
        ring: raw_rings.get(ring)
        if raw_rings.get(ring) in RESCUE_MAZE_COGNITIVE_RING_COLORS
        else "Y"
        for ring in RESCUE_MAZE_COGNITIVE_RING_KEYS
    }


def cognitive_ring_status(rings):
    """Map a set of 5 ring colors to a victim status per the 2026 rules:
    2=harmed, 1=stable, 0=unharmed, anything else=dummy (source:
    ``helper/mazeMapPDF.js`` ``getVictimStatus``)."""
    total = sum(
        RESCUE_MAZE_COGNITIVE_COLOR_VALUES.get(rings.get(k), 0)
        for k in RESCUE_MAZE_COGNITIVE_RING_KEYS
    )
    return RESCUE_MAZE_COGNITIVE_STATUS_BY_TOTAL.get(total, RESCUE_MAZE_COGNITIVE_STATUS_DUMMY)


def normalize_maze_map_definition(data, *, instance=None):
    """Normalize CMS ``MazeMap`` JSON (or our own export) into the editor
    contract.

    Grid coordinates follow the CMS convention exactly: a ``width`` x
    ``length`` maze occupies a ``(2*width+1)`` x ``(2*length+1)`` coordinate
    space where odd/odd positions are tiles, one-odd-one-even positions are
    walls, and even/even positions are illegal (unused post corners).

    Victims and cognitive targets follow the *current* (2026) source
    (``rcj-rescue-cms-1``, not the older ``rcj-rescue-cms-migration``
    snapshot): PHI/PSI/OMEGA letter victims and 5-ring "Cognitive" targets.
    Legacy H/S/U/Red/Yellow/Green values are still accepted so an older CMS
    export round-trips, but are not offered by the editor UI.
    """

    if not isinstance(data, dict):
        raise forms.ValidationError("Map data must be a JSON object.")

    width = max(int(data.get("width") or getattr(instance, "width", 1) or 1), 1)
    length = max(int(data.get("length") or getattr(instance, "length", 1) or 1), 1)
    height = max(int(data.get("height") or getattr(instance, "height", 1) or 1), 1)
    duration = max(
        int(
            data.get("duration")
            or data.get("duration_seconds")
            or getattr(instance, "duration_seconds", 480)
            or 480
        ),
        0,
    )
    league_type = data.get("leagueType")
    if league_type not in (RESCUE_MAZE_LEAGUE_TYPE_STANDARD, RESCUE_MAZE_LEAGUE_TYPE_ENTRY):
        league_type = RESCUE_MAZE_LEAGUE_TYPE_STANDARD

    raw_start = data.get("startTile") if isinstance(data.get("startTile"), dict) else {}
    try:
        start_tile = {
            "x": int(raw_start.get("x", 0) or 0),
            "y": int(raw_start.get("y", 0) or 0),
            "z": int(raw_start.get("z", 0) or 0),
        }
    except TypeError, ValueError:
        start_tile = {"x": 0, "y": 0, "z": 0}
    max_x, max_y = 2 * width, 2 * length
    start_valid = (
        start_tile["x"] % 2 == 1
        and start_tile["y"] % 2 == 1
        and 0 <= start_tile["x"] <= max_x
        and 0 <= start_tile["y"] <= max_y
        and 0 <= start_tile["z"] < height
    )
    if not start_valid:
        start_tile = {"x": 0, "y": 0, "z": 0}  # "not set yet" sentinel, matches CMS

    definition = {
        "name": data.get("name") or getattr(instance, "name", ""),
        "width": width,
        "length": length,
        "height": height,
        "duration": duration,
        "finished": bool(data.get("finished") or data.get("is_finished")),
        "leagueType": league_type,
        "startTile": start_tile,
        "cells": {},
    }

    raw_cells = data.get("cells")
    entries = []
    if isinstance(raw_cells, dict):
        for cell_key, raw_cell in raw_cells.items():
            if not isinstance(raw_cell, dict):
                continue
            try:
                coords = tuple(int(part) for part in str(cell_key).split(","))
            except ValueError:
                continue
            if len(coords) != 3:
                continue
            entries.append((coords, raw_cell))
    elif isinstance(raw_cells, list):
        for raw_cell in raw_cells:
            if not isinstance(raw_cell, dict):
                continue
            try:
                coords = (
                    int(raw_cell.get("x")),
                    int(raw_cell.get("y")),
                    int(raw_cell.get("z", 0) or 0),
                )
            except TypeError, ValueError:
                continue
            entries.append((coords, raw_cell))

    for (x, y, z), raw_cell in entries:
        if x < 0 or y < 0 or z < 0 or x > max_x or y > max_y or z >= height:
            continue  # out of bounds for the current dimensions
        odd_x, odd_y = x % 2 == 1, y % 2 == 1
        if not odd_x and not odd_y:
            continue  # illegal placement: neither a tile spot nor a wall spot
        cell_key = f"{x},{y},{z}"
        if odd_x and odd_y:
            raw_tile = raw_cell.get("tile") if isinstance(raw_cell.get("tile"), dict) else raw_cell
            raw_victims = (
                raw_tile.get("victims") if isinstance(raw_tile.get("victims"), dict) else {}
            )
            raw_cognitive = (
                raw_tile.get("cognitiveTargets")
                if isinstance(raw_tile.get("cognitiveTargets"), dict)
                else {}
            )
            change_floor_to = raw_tile.get("changeFloorTo")
            try:
                change_floor_to = int(change_floor_to) if change_floor_to is not None else None
            except TypeError, ValueError:
                change_floor_to = None
            if change_floor_to is not None and not (0 <= change_floor_to < height):
                change_floor_to = None
            victims = {
                edge: _maze_victim(raw_victims.get(edge)) for edge in RESCUE_MAZE_VICTIM_EDGES
            }
            cognitive_targets = {}
            for edge in RESCUE_MAZE_VICTIM_EDGES:
                if victims[edge] != "Cognitive":
                    cognitive_targets[edge] = None
                    continue
                raw_edge_target = (
                    raw_cognitive.get(edge) if isinstance(raw_cognitive.get(edge), dict) else {}
                )
                cognitive_targets[edge] = {
                    "rings": _maze_cognitive_rings(raw_edge_target.get("rings"))
                }
            tile = {
                **{flag: bool(raw_tile.get(flag)) for flag in MAZE_TILE_FLAGS},
                "victims": victims,
                "cognitiveTargets": cognitive_targets,
                "changeFloorTo": change_floor_to,
            }
            if league_type == RESCUE_MAZE_LEAGUE_TYPE_ENTRY:
                # Rescue Maze Entry drops elevated terrain *and* the whole
                # victim/cognitive-target placement UI (source: mazeMap.js
                # pre-save hook + maze_editor_modal_2026.html's
                # `ng-if="leagueType == 'standard'"` around the victim
                # table), silently clearing rather than rejecting.
                tile["steps"] = False
                tile["ramp"] = False
                tile["blue"] = False
                tile["victims"] = {edge: "None" for edge in RESCUE_MAZE_VICTIM_EDGES}
                tile["cognitiveTargets"] = {edge: None for edge in RESCUE_MAZE_VICTIM_EDGES}
            definition["cells"][cell_key] = {"isTile": True, "isWall": False, "tile": tile}
        else:
            if not raw_cell.get("isWall"):
                continue  # an absent wall spot carries no data worth keeping
            definition["cells"][cell_key] = {
                "isTile": False,
                "isWall": True,
                "halfWall": int(raw_cell.get("halfWall") or 0),
            }

    return definition


class RescueMazeMapEditorForm(forms.ModelForm):
    """Save CMS-compatible Maze editor metadata and cell/wall JSON.

    Maze maps don't use the Line-only live/dead victim capsule columns --
    victims are placed per-cell inside ``definition``, so those columns are
    simply excluded here and stay at their unused model defaults.
    """

    is_finished = MapStatusField()

    definition_json = forms.CharField(
        required=False, widget=forms.HiddenInput(attrs={"data-map-definition-input": "true"})
    )
    league_type = forms.ChoiceField(
        choices=RESCUE_MAZE_LEAGUE_TYPE_CHOICES,
        initial=RESCUE_MAZE_LEAGUE_TYPE_STANDARD,
        widget=forms.Select(attrs={"data-map-league-type": "true"}),
    )

    class Meta:
        model = RescueMap
        fields = ["name", "width", "length", "height", "duration_seconds", "is_finished"]
        widgets = {
            "width": forms.NumberInput(attrs={"data-map-width": "true", "min": 1}),
            "length": forms.NumberInput(attrs={"data-map-length": "true", "min": 1}),
            "height": forms.NumberInput(attrs={"data-map-height": "true", "min": 1}),
            "duration_seconds": forms.NumberInput(attrs={"data-map-duration": "true", "min": 0}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        existing = self.instance.definition if self.instance.pk else {}
        if isinstance(existing, dict) and existing.get("leagueType"):
            self.fields["league_type"].initial = existing["leagueType"]

    def clean_definition_json(self):
        raw = self.cleaned_data.get("definition_json") or "{}"
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError("Map data is not valid JSON.") from exc
        data["leagueType"] = self.data.get("league_type") or data.get("leagueType")
        definition = normalize_maze_map_definition(data, instance=self.instance)
        for coord, cell in definition["cells"].items():
            tile = cell.get("tile")
            if not tile:
                continue
            z = int(coord.split(",")[2])
            has_elevator = tile["changeFloorTo"] is not None and tile["changeFloorTo"] != z
            has_special = has_elevator or any(tile[flag] for flag in MAZE_TILE_FLAGS)
            has_victim = any(tile["victims"][edge] != "None" for edge in RESCUE_MAZE_VICTIM_EDGES)
            if has_special and has_victim:
                raise forms.ValidationError(
                    f"Tile {coord}: a victim marker can't share a cell with "
                    "checkpoint/black/steps/speedbump/ramp/blue/red/an active floor transition."
                )
            if tile["black"] and tile["checkpoint"]:
                raise forms.ValidationError(
                    f"Tile {coord}: a tile can't be both black and a checkpoint."
                )
            if tile["black"] and tile["steps"]:
                raise forms.ValidationError(f"Tile {coord}: a tile can't be both black and steps.")
        return definition

    def clean(self):
        cleaned = super().clean()
        definition = cleaned.get("definition_json")
        if definition and definition["startTile"] == {"x": 0, "y": 0, "z": 0}:
            raise forms.ValidationError(
                'Set a starting tile (click a tile, then check "Start") before saving.'
            )
        return cleaned

    def save(self, commit=True):
        definition = self.cleaned_data.get("definition_json", {})
        definition.update(
            {
                "name": self.instance.name,
                "width": self.instance.width,
                "length": self.instance.length,
                "height": self.instance.height,
                "duration": self.instance.duration_seconds,
                "finished": self.instance.is_finished,
                "leagueType": self.cleaned_data.get(
                    "league_type", RESCUE_MAZE_LEAGUE_TYPE_STANDARD
                ),
            }
        )
        self.instance.definition = definition
        return super().save(commit=commit)


class RescueMazeMapImportForm(forms.Form):
    """Import a CMS MazeMap JSON export or a scoreboard-native maze export."""

    file = forms.FileField()

    def __init__(self, *args, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance = instance

    def clean_file(self):
        upload = self.cleaned_data["file"]
        data = _load_map_json(upload)
        if not isinstance(data, dict) or "cells" not in data:
            raise forms.ValidationError("This file is not a maze map export.")
        try:
            return normalize_maze_map_definition(data, instance=self.instance)
        except (TypeError, ValueError) as exc:
            raise forms.ValidationError("This file is not a valid Maze map export.") from exc


class RescueRunForm(forms.ModelForm):
    """Insert or edit a single run. Bulk scheduling should go through the
    schedule generator (``RescueScheduleGeneratorForm``); this form remains
    for one-off stragglers and edits from the run overview page."""

    #: Read and shown in the tournament's timezone (see ``__init__``).
    start_time = forms.DateTimeField(required=False)

    time_seconds = RunTimeField(required=False)

    class Meta:
        model = RescueRun
        fields = [
            "round",
            "team",
            "field",
            "map",
            "start_time",
            "normalization_group",
            "status",
            "score",
            "time_seconds",
            "adjustment",
            "comment",
        ]
        widgets = {
            "comment": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage = stage
        limit = run_time_limit(stage, self.instance.map if self.instance.map_id else None)
        self.fields["time_seconds"].help_text = f"Maximum {limit // 60:02d}:{limit % 60:02d}."
        self.fields["adjustment"].label = "Score adjustment (%)"
        if stage.stage_type not in RUN_STAGE_TYPES:
            raise ValidationError("Runs are only available for Rescue Line/Maze/Simulation stages.")
        tournament = stage.league.tournament
        localize_datetime_fields(self, tournament, "start_time")
        self.fields["round"].queryset = RescueRound.objects.filter(tournament=tournament).order_by(
            "name"
        )
        self.fields["round"].required = False
        self.fields["team"].queryset = stage.league.teams.order_by("name")
        self.fields["team"].required = False
        self.fields["field"].queryset = RescueField.objects.filter(tournament=tournament).order_by(
            "name"
        )
        for name in ("round", "field"):
            field = self.fields[name]
            field.choices = [
                ("", "---------"),
                *[(obj.pk, obj.name) for obj in sorted(field.queryset, key=natural_name_key)],
            ]
        if stage.stage_type in MAP_STAGE_TYPES:
            self.fields["map"].queryset = stage.rescue_maps.filter(is_finished=True).order_by(
                "name"
            )
            self.fields["map"].required = True
        else:
            # Simulation has no map concept at all (source: models/simRun.js
            # carries no ``map`` field) -- drop the field entirely rather
            # than show an always-empty, always-irrelevant dropdown.
            del self.fields["map"]

    def clean(self):
        cleaned = super().clean()
        map_ = cleaned.get("map")
        # Preserve imported values when correcting unrelated result fields.
        # A new map or elapsed time must satisfy today's course duration.
        time_changed = cleaned.get("time_seconds") != self.instance.time_seconds
        map_changed = (map_.pk if map_ else None) != self.instance.map_id
        if "time_seconds" in cleaned and (not self.instance.pk or time_changed or map_changed):
            try:
                validate_run_time(cleaned["time_seconds"], self.stage, map_)
            except ValidationError as exc:
                self.add_error("time_seconds", exc)
        start = cleaned.get("start_time")
        original_start = self.instance.start_time
        # The datetime-local widget displays minutes. Preserve seconds from
        # an imported start if its displayed minute was left unchanged.
        if (
            self.instance.pk
            and original_start
            and start
            and original_start.replace(second=0, microsecond=0) == start
        ):
            cleaned["start_time"] = start = original_start
        if not self.instance.pk or start != original_start:
            try:
                validate_tournament_date(start, self.stage.league.tournament)
            except ValidationError as exc:
                self.add_error("start_time", exc)
        status = cleaned.get("status")
        has_result = cleaned.get("score") or cleaned.get("time_seconds")
        if status in RescueRun.UNPLAYED_STATUSES and has_result:
            if "status" in self.changed_data:
                self.add_error(
                    "status",
                    "A run with a score or time is played: choose Running, Scored or Signed "
                    "(unplayed runs are not ranked), or clear the score and time.",
                )
            else:
                cleaned["status"] = RescueRun.status_for_result(
                    status, cleaned.get("score"), cleaned.get("time_seconds")
                )
        return cleaned

    def save(self, commit=True):
        self.instance.stage = self.stage
        return super().save(commit=commit)


#: Schedule-mode choices for the generator, matching the source CMS exactly
#: (``games_bulk.js``): "scrambled" rotates teams across fields/maps so every
#: team plays every map once; "fixedMap" pins one map/normalization group to
#: the whole round across every field.
SCHEDULE_MODE_CHOICES = [
    (SCHEDULE_MODE_SCRAMBLED, "Scrambled / Rotating Normalization Groups"),
    (SCHEDULE_MODE_FIXED_MAP, "Fixed Map / Fixed Normalization Group"),
]


class RescueRankingConfigForm(forms.ModelForm):
    """Host-editable per-stage ranking mode/best-N/disclose settings
    (source: CMS ``competition.leagues[].mode/num/disclose``, moved to
    stage scope -- see ``rescue.models.RescueRankingConfig``)."""

    class Meta:
        model = RescueRankingConfig
        fields = ["mode", "best_n", "disclose"]
        widgets = {"best_n": forms.NumberInput(attrs={"min": 1})}


class RescueScheduleGeneratorForm(forms.Form):
    """Configuration for the bulk schedule generator (Bulk Registration ->
    Generator tab in the source CMS)."""

    teams = forms.ModelMultipleChoiceField(queryset=Team.objects.none())
    rounds = forms.ModelMultipleChoiceField(queryset=RescueRound.objects.none())
    fields_ = forms.ModelMultipleChoiceField(queryset=RescueField.objects.none(), label="Fields")
    maps = forms.ModelMultipleChoiceField(queryset=RescueMap.objects.none(), required=False)
    days = forms.IntegerField(min_value=1, initial=1)
    slot_minutes = forms.IntegerField(min_value=1, initial=12)
    small_break_multiplier = forms.IntegerField(min_value=0, initial=3)
    lunch_minutes = forms.IntegerField(min_value=0, initial=90)
    #: Read and shown in the tournament's timezone (see ``__init__``).
    start_time = forms.DateTimeField()
    schedule_mode = forms.ChoiceField(
        choices=SCHEDULE_MODE_CHOICES, initial=SCHEDULE_MODE_SCRAMBLED
    )

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage = stage
        tournament = stage.league.tournament
        localize_datetime_fields(self, tournament, "start_time")
        self.fields["teams"].queryset = stage.league.teams.order_by("name")
        self.fields["rounds"].queryset = RescueRound.objects.filter(tournament=tournament).order_by(
            "name"
        )
        self.fields["fields_"].queryset = RescueField.objects.filter(
            tournament=tournament
        ).order_by("name")
        self.fields["maps"].queryset = stage.rescue_maps.filter(is_finished=True).order_by("name")
        self.fields["start_time"].initial = timezone.make_aware(
            datetime.combine(tournament.start_date, time(9)), tournament_tz(tournament)
        )
        for name in ("teams", "rounds", "fields_", "maps"):
            field = self.fields[name]
            field.widget = forms.CheckboxSelectMultiple()
            field.choices = [
                (obj.pk, obj.name) for obj in sorted(field.queryset, key=natural_name_key)
            ]
        # Default ``label_from_instance`` renders ``RescueMap.__str__``
        # ("<stage name> (<league name>): <map name>") -- redundant and
        # too wide for this select's column here, since every option is
        # already scoped to this one stage. Show just the map name.
        self.fields["maps"].label_from_instance = lambda obj: obj.name

    def clean(self):
        cleaned = super().clean()
        rounds = cleaned.get("rounds")
        maps = cleaned.get("maps")
        fields_qs = cleaned.get("fields_")
        if self.stage.stage_type in MAP_STAGE_TYPES and rounds is not None and maps is not None:
            if not maps:
                self.add_error("maps", "Select at least one map.")
            elif len(rounds) != len(maps):
                self.add_error(
                    "rounds", "Number of selected rounds must match number of selected maps."
                )
        if rounds is not None and fields_qs:
            if len(rounds) % len(fields_qs) != 0:
                self.add_error(
                    "rounds",
                    "For a valid schedule, the number of rounds must be divisible by "
                    "the number of selected fields.",
                )
            else:
                expected_days = len(rounds) // len(fields_qs)
                days = cleaned.get("days")
                if days is not None and days != expected_days:
                    self.add_error(
                        "days",
                        f"Selected days ({days}) must equal rounds / fields ({expected_days}). "
                        "Each field hosts one map per day, so select that many tournament days.",
                    )
        try:
            validate_tournament_date(cleaned.get("start_time"), self.stage.league.tournament)
        except ValidationError as exc:
            self.add_error("start_time", exc)
        return cleaned


class RescueCsvImportForm(forms.Form):
    """Upload a filled-in schedule CSV template (Bulk Registration -> CSV
    Import tab)."""

    file = forms.FileField()


class RescueReviewAssignmentForm(forms.Form):
    """Add one (block, reviewer, optional team) grant on
    ``rescue.review.RescueReviewAssignmentView``. ``team`` left blank
    means "every team in the league" (``ReviewAssignment.team``
    nullable)."""

    review_block = forms.ModelChoiceField(
        queryset=ReviewBlock.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    reviewer = forms.ModelChoiceField(
        queryset=DocumentReviewer.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    team = forms.ModelChoiceField(
        queryset=Team.objects.none(),
        required=False,
        empty_label="All teams",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, league, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["review_block"].queryset = ReviewBlock.objects.filter(
            league=league, config__kind=current_kind()
        )
        self.fields["reviewer"].queryset = DocumentReviewer.objects.filter(
            league=league
        ).select_related("user")
        self.fields["team"].queryset = league.teams.order_by("name")


class RescueReviewAssignmentCsvImportForm(forms.Form):
    """Upload a bulk reviewer-assignment CSV (Review config -> Assignments
    -> CSV import): columns ``ReviewerEmail``, ``BlockTitle``, ``TeamName``
    (``TeamName`` optional, blank applies to every team)."""

    file = forms.FileField()


class CabinetFileUploadForm(forms.Form):
    """Upload one file into a Cabinet folder (league- or team-scoped).

    A plain Form, not a ModelForm: the target folder (league vs team) is
    resolved by the view from the URL, not from form data -- there is
    nothing here to bind directly to a ``CabinetFile`` instance. See
    ``rescue/cabinet.py``.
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


class RescueDocumentConfigForm(forms.ModelForm):
    """Host-facing config builder for one league's Document Submission
    settings (``rescue/documents.py``'s ``RescueDocumentConfigView``).

    The server-side contract is deliberately unchanged from the earlier
    v1 raw-JSON-only editor: ``blocks_json`` is still a plain ``CharField``
    bound to a hidden/fallback ``<textarea name="blocks_json">``, still
    validated by ``validate_blocks_shape`` in ``clean_blocks_json`` below.
    ``templates/rescue/document_config.html`` +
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
        model = DocumentConfig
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


class RescueTeamDocumentForm(forms.ModelForm):
    """Single-row host edit of one team's document-submission access
    (``rescue/documents.py``'s ``RescueTeamDocumentListView``)."""

    class Meta:
        model = TeamDocument
        fields = ["enabled", "public", "deadline", "penalty_percent"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["deadline"].required = False
        localize_datetime_fields(self, tournament, "deadline")


class RescueDocumentFileUploadForm(forms.Form):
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


class RescueDocumentAnswerImageUploadForm(forms.Form):
    """Validates one inline image dropped/pasted/uploaded into a rich-text
    ``input``-answer's Quill editor (``RescueDocumentAnswerImageUploadView``).
    Same picture allowlist as ``RescueDocumentFileUploadForm``'s ``picture``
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


class RescueSurveyCreateForm(forms.ModelForm):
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


class RescueSurveyBuilderForm(forms.ModelForm):
    """Host-facing builder for one Survey's settings + targeting +
    questions (``rescue/surveys.py``'s ``RescueSurveyBuilderView``).

    Intentionally minimal v1, same reasoning as
    ``RescueDocumentConfigForm``: ``questions`` is edited as raw JSON in a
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
        self.fields["teams"].widget = forms.CheckboxSelectMultiple()
        self.fields["teams"].queryset = Team.objects.filter(league__in=leagues).order_by(
            "league__abbrev", "name"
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
    application-agnostic 20 MB cap (see ``rescue/surveys.py``'s module
    docstring for why, unlike Documents' per-type allowlist). ``MAX_FILE_BYTES``
    is a class attribute, not a nested dict, so a test can shrink it via
    monkeypatch without fabricating an oversized upload -- mirrors
    ``RescueDocumentFileUploadForm``."""

    MAX_FILE_BYTES = 20 * 1024 * 1024

    file = forms.FileField()

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > self.MAX_FILE_BYTES:
            raise forms.ValidationError(
                f"File is too large (max {self.MAX_FILE_BYTES // (1024 * 1024)} MB)."
            )
        return upload
