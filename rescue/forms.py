"""Forms for Rescue-specific tournament workflows."""

import copy
import datetime
import json

from django import forms
from django.core.exceptions import ValidationError

from core.concurrency import ModelForm, Stale, TokenFormMixin
from core.forms.datetime import localize_datetime_fields
from core.models import Field, Stage, Team
from core.numbering import order_choices_naturally
from core.teams.csv_import import JSON_NUL_ERROR, ParsedImport, contains_nul, decode_upload
from core.web.widgets import PickList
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
    clear_no_show,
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


class RescueMapEditorForm(ModelForm):
    """Save CMS-compatible Line editor metadata and tile JSON."""

    token_extra_fields = ("definition",)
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


class RescueMazeMapEditorForm(ModelForm):
    """Save CMS-compatible Maze editor metadata and cell/wall JSON.

    Maze maps don't use the Line-only live/dead victim capsule columns --
    victims are placed per-cell inside ``definition``, so those columns are
    simply excluded here and stay at their unused model defaults.
    """

    token_extra_fields = ("definition",)
    definition_json = forms.CharField(
        required=False, widget=forms.HiddenInput(attrs={"data-map-definition-input": "true"})
    )
    league_type = forms.ChoiceField(
        choices=RESCUE_MAZE_LEAGUE_TYPE_CHOICES,
        initial=RESCUE_MAZE_LEAGUE_TYPE_STANDARD,
        widget=PickList(
            single=True, label="League type", option_attrs={"data-map-league-type": "true"}
        ),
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
            status_change(self.instance, self.instance.status, save=False)
        elif self.instance.status == RescueRun.Status.NO_SHOW:
            set_no_show(self.instance, save=False)  # ``clean`` has already zeroed score and time
        else:
            clear_no_show(self.instance)
        return super().save(commit=commit)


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

    def token_values(self, obj):
        from rescue.models import RescuePublishedRound

        return {
            **super().token_values(obj),
            "published_rounds": sorted(
                RescuePublishedRound.objects.filter(stage=obj.stage).values_list(
                    "round_id", flat=True
                )
            ),
        }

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
