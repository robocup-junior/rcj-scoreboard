"""The stage form and the forms for a stage's team entries."""

import json

from django import forms
from django.db import transaction
from django.utils.html import format_html

from core.forms.team import PinnedParentUniqueMixin
from core.models import Stage, StageEntry, Team
from core.web.widgets import PickList, team_league_group
from soccer.models import _SOCCER_TYPE_FIELD as _STAGE_TYPE_CONFIG_FIELD
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_SINGLE_ROUND,
    MAX_RR_LEGS,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
    knockout_choice_for,
    knockout_choices,
    max_rounds_for,
    parse_knockout_choice,
    plays_third_place,
)

_STAGE_TYPE_CHOICES = [
    (STAGE_TYPE_ROUND_ROBIN, "Round-robin"),
    (STAGE_TYPE_SWISS, "Swiss"),
    (STAGE_TYPE_SINGLE_ELIM, "Single elimination"),
]


class _CheckboxWithMarker(forms.CheckboxInput):
    """A checkbox that also posts a hidden ``false`` under its own name, before the box.

    An unticked box posts nothing, so without the marker it looks the same as a form that has
    no such box (a page opened before the box existed). The box's own value comes last and wins.
    """

    def render(self, name, value, attrs=None, renderer=None):
        return format_html(
            '<input type="hidden" name="{}" value="false">{}',
            name,
            super().render(name, value, attrs, renderer),
        )


# Suggested stage names, used while the host hasn't typed one.
_STAGE_DEFAULT_NAMES = {
    STAGE_TYPE_ROUND_ROBIN: "Group stage",
    STAGE_TYPE_SWISS: "Swiss",
    STAGE_TYPE_SINGLE_ELIM: "Knockout",
}

#: The stage name's explanation, on the stage form and the wizard's Stages step.
STAGE_NAME_HELP = (
    "A stage is one phase of the league, such as Swiss or knockout; "
    "its rounds are created inside it."
)


class StageForm(forms.ModelForm):
    """Stage name + type, plus the type's value on the one-to-one ``SoccerStageConfig``.

    ``league`` / ``order`` / ``league_app`` are set by the view and ``status`` by
    the fixture pipeline. Only the config field matching ``stage_type`` is
    required; ``save()`` writes it and nulls the other two. On create, a blank
    ``name`` falls back to the type's suggested name.
    """

    stage_type = forms.ChoiceField(
        choices=_STAGE_TYPE_CHOICES,
        widget=PickList(single=True, label="Stage type", attrs={"data-stage-type-select": ""}),
    )
    rr_legs = forms.IntegerField(
        min_value=1,
        max_value=MAX_RR_LEGS,
        required=False,
        initial=1,
        label="Round-robin legs",
        help_text="How many times each pair plays: 1 single, 2 double, 3 triple, and so on.",
    )
    swiss_rounds = forms.IntegerField(
        min_value=1,
        # PositiveIntegerField's max: an oversized value is a form error, not a DB overflow.
        max_value=2_147_483_647,
        required=False,
        label="Swiss rounds",
        help_text="Total number of Swiss rounds to run.",
    )
    auto_pair_next_round = forms.BooleanField(
        required=False,
        widget=_CheckboxWithMarker,
        label="Pair the next round automatically when all results are in",
        help_text=(
            "Off by default. When on, the next Swiss round is paired as soon as the last "
            "result of a round is saved, up to the rounds planned. Scheduling and publishing "
            "stay with you."
        ),
    )
    # Holds a bracket size ("4") or a format name; ``clean`` turns it into the stored pair.
    se_bracket_size = forms.ChoiceField(
        choices=knockout_choices(),
        required=False,
        label="Knockout starts with",
        help_text=(
            "What the stage plays. A bracket plays through to the final and byes fill any gap; "
            "Semi-finals, Quarter-finals and Round of 16 play that round only and take exactly "
            "that many teams. A page playoff takes 3 teams, or 4 with a third-place match."
        ),
        widget=PickList(single=True, label="Knockout starts with"),
    )
    third_place_match = forms.BooleanField(
        required=False,
        label="Play a third-place match",
        help_text=(
            "The two semi-final losers play for third place. On a Final stage this plays a final "
            "and a small final: the stage takes the 2 winners and the 2 losers of the "
            "semi-finals before it."
        ),
    )

    referees_per_match = forms.IntegerField(
        min_value=0,
        max_value=5,
        required=False,
        label="Minimum referees per match",
        help_text="Blank uses the tournament's schedule setting.",
    )
    referees_per_match_max = forms.IntegerField(
        min_value=0,
        max_value=5,
        required=False,
        label="Maximum referees per match",
        help_text="The referee planner gives a match no more than this many (at most 5). "
        "Blank uses the tournament's setting.",
    )
    seed_source_stage = forms.ModelChoiceField(
        queryset=Stage.objects.none(),
        required=False,
        blank=True,  # Django drops empty_label for a radio widget otherwise
        empty_label="Entered by hand",
        label="Teams come from",
        help_text="An earlier stage whose standings seed this one. Advance takes its top teams.",
        widget=PickList(single=True, label="Teams come from"),
    )
    takes_left_out = forms.BooleanField(
        required=False,
        label="Takes the teams the stage before left out",
        help_text=(
            "A consolation stage: it takes the next places of that stage's standings, after the "
            "places an earlier stage takes from it. Without the tick a knockout takes the top "
            "teams for its size, and any other stage takes every team."
        ),
    )

    class Meta:
        model = Stage
        fields = ["name", "stage_type"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._set_up_feeds()
        self._set_up_source(league)
        name = self.fields["name"]
        name.help_text = STAGE_NAME_HELP
        if self.instance.pk is None:
            # Suggest a name on create only; an edit keeps the stored name required.
            name.required = False
            # stage_config_toggle.js swaps the suggestion while the name is untouched;
            # a re-rendered (bound) form shows the host's submitted name, so no swap.
            if not self.is_bound:
                name.widget.attrs["data-stage-name-defaults"] = json.dumps(_STAGE_DEFAULT_NAMES)
            self._suggest_swiss_rounds(league)
            stage_type = self.initial.get("stage_type", _STAGE_TYPE_CHOICES[0][0])
            if stage_type:
                self.initial.setdefault("name", _STAGE_DEFAULT_NAMES[stage_type])
            else:
                # Nothing is suggested after a final: the host chooses the type.
                self.fields["stage_type"].choices = [("", "Choose a type"), *_STAGE_TYPE_CHOICES]
        if self.is_bound:
            # Drop the other types' values (stale JS-hidden inputs) before field
            # validation, or an invalid one would block a submit on a hidden field.
            keep = _STAGE_TYPE_CONFIG_FIELD.get(self.data.get(self.add_prefix("stage_type")))
            self.data = self.data.copy()
            for name in _STAGE_TYPE_CONFIG_FIELD.values():
                if name != keep:
                    self.data.pop(self.add_prefix(name), None)
        config = getattr(self.instance, "soccer_config", None)
        if config is not None:
            for name in _STAGE_TYPE_CONFIG_FIELD.values():
                if getattr(config, name) is not None:
                    self.initial.setdefault(name, getattr(config, name))
            self.initial["third_place_match"] = (
                plays_third_place(config)
                if config.se_bracket_size is not None
                else config.third_place_match
            )
            self.initial["auto_pair_next_round"] = config.auto_pair_next_round
            if config.se_bracket_size is not None:
                self.initial["se_bracket_size"] = knockout_choice_for(config)
            self.initial.setdefault("referees_per_match", config.referees_per_match)
            self.initial.setdefault("referees_per_match_max", config.referees_per_match_max)
        if self.instance.pk is not None and self.instance.matches.exists():
            # The bracket was generated with this value; changing it needs an unfreeze.
            third = self.fields["third_place_match"]
            third.disabled = True
            # Marks the lock for stage_config_toggle.js, which re-enables inputs it shows.
            third.widget.attrs["data-locked"] = "true"
            third.help_text = "Fixtures exist; unlock the team list to change."

    def _suggest_swiss_rounds(self, league):
        """A new stage's Swiss rounds start at the count suggested for the teams it plays with,
        as the wizard's Stages step suggests it: the active entries of the stage it takes its
        teams from ("Add a stage after this…"), else the league's teams (5 without teams).
        The create view checks the rounds against the same source entries."""
        from soccer.stages.series import suggested_rounds

        league = league or getattr(self.instance, "league", None)
        if league is None or not league.pk:
            self.initial.setdefault("swiss_rounds", suggested_rounds(0))
            return
        source = self.initial.get("seed_source_stage")
        teams = 0
        if source is not None:
            teams = StageEntry.objects.filter(
                stage_id=getattr(source, "pk", source),
                stage__league=league,
                status=StageEntry.Status.ACTIVE,
            ).count()
        self.initial.setdefault("swiss_rounds", suggested_rounds(teams or league.teams.count()))

    def _set_up_feeds(self):
        """The stages that take their teams from this one, and the cut they take (read-only).

        The cut is stored on this stage's config (one value, read by standings and Advance),
        but edited only on the receiving stage's form.
        """
        self.feeds = []
        self.cut = None
        if self.instance.pk is None:
            return
        self.feeds = list(
            Stage.objects.filter(soccer_config__seed_source_stage=self.instance).order_by("order")
        )
        config = getattr(self.instance, "soccer_config", None)
        from soccer.stages.intake import cut_for

        self.cut = cut_for(self.instance) if config is not None else None

    def _set_up_source(self, league):
        """ "Teams come from [earlier stage], top N": only when the league has an earlier stage."""
        league = league or getattr(self.instance, "league", None)
        candidates = Stage.objects.none()
        if league is not None and league.pk:
            candidates = league.stages.filter(league_app="soccer").order_by("order")
            if self.instance.pk is not None:
                candidates = candidates.filter(order__lt=self.instance.order)
        if not candidates.exists():
            del self.fields["seed_source_stage"], self.fields["takes_left_out"]
            return
        self.fields["seed_source_stage"].queryset = candidates
        config = getattr(self.instance, "soccer_config", None)
        source = config.seed_source_stage if config is not None else None
        if source is not None:
            self.initial.setdefault("seed_source_stage", source.pk)
            self.initial.setdefault("takes_left_out", config.takes_left_out)
        if self.instance.pk is not None and self.instance.matches.exists():
            # Seeded from this source already: changing it needs an unfreeze.
            for name in ("seed_source_stage", "takes_left_out"):
                self.fields[name].disabled = True
            self.fields[
                "seed_source_stage"
            ].help_text = "Fixtures exist; unlock the team list to change."

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("takes_left_out") and not self._effective_source(cleaned):
            self.add_error("takes_left_out", "Choose the stage the teams come from first.")
        if (
            self.instance.pk is None
            and not cleaned.get("name")
            and cleaned.get("stage_type") in _STAGE_DEFAULT_NAMES
        ):
            cleaned["name"] = _STAGE_DEFAULT_NAMES[cleaned["stage_type"]]
        field = _STAGE_TYPE_CONFIG_FIELD.get(cleaned.get("stage_type"))
        # A field that failed its own validation is absent from cleaned_data;
        # don't stack a misleading "required" error on top.
        if not field or field in self.errors:
            return cleaned
        least, most = cleaned.get("referees_per_match"), cleaned.get("referees_per_match_max")
        if least is not None and most is not None and most < least:
            self.add_error("referees_per_match_max", "The maximum cannot be below the minimum.")
        if cleaned.get(field) in (None, ""):
            self.add_error(field, "This field is required for this stage type.")
        elif field == "swiss_rounds":
            self._check_swiss_rounds_feasible(cleaned[field])
        elif field == "se_bracket_size":
            knockout_format, size = parse_knockout_choice(
                cleaned[field], third_place_match=cleaned.get("third_place_match")
            )
            cleaned["knockout_format"], cleaned[field] = knockout_format, size
            if knockout_format == KNOCKOUT_FINAL_THIRD:
                cleaned["third_place_match"] = True  # the format is a final plus a third place
            elif knockout_format == KNOCKOUT_SINGLE_ROUND:
                cleaned["third_place_match"] = False  # one round, nothing else
        return cleaned

    def check_entry_count(self, entry_count):
        """Check Swiss rounds for a new stage the view fills with ``entry_count`` teams.

        Called by the view under its lock, after ``is_valid()``; returns whether the
        form is still valid.
        """
        rounds = self.cleaned_data.get("swiss_rounds")
        if self.cleaned_data.get("stage_type") == STAGE_TYPE_SWISS and rounds is not None:
            self._check_swiss_rounds_feasible(rounds, entry_count)
        return not self.errors

    def _check_swiss_rounds_feasible(self, swiss_rounds, n=None):
        # Only checkable once the stage has >= 2 active entries; before that the
        # fixture generator is the gate, as in SoccerStageConfig.clean(). A new
        # stage has none unless the view passes the count it will enter.
        if n is None:
            if self.instance.pk is None:
                return
            n = self.instance.entries.filter(status=StageEntry.Status.ACTIVE).count()
        if n >= 2 and swiss_rounds > max_rounds_for(n):
            self.add_error(
                "swiss_rounds",
                forms.ValidationError(
                    "A Swiss stage with %(n)s teams admits at most %(r_max)s "
                    "rounds before rematches become forced.",
                    params={"n": n, "r_max": max_rounds_for(n)},
                ),
            )

    def save(self, commit=True):
        with transaction.atomic():
            stage = super().save(commit=commit)
            if commit:
                self._save_config(stage)
        return stage

    def _save_config(self, stage):
        # update_or_create rather than the cached reverse relation: a concurrent
        # request may have created the row since __init__ read it. Seeding
        # fields stay out of ``defaults`` so a type edit keeps them.
        defaults = dict.fromkeys(_STAGE_TYPE_CONFIG_FIELD.values())
        field_name = _STAGE_TYPE_CONFIG_FIELD[stage.stage_type]
        defaults[field_name] = self.cleaned_data[field_name]
        defaults["knockout_format"] = KNOCKOUT_BRACKET
        # A form that lacks the box (a page opened before it existed) must not switch it off.
        swiss = stage.stage_type == STAGE_TYPE_SWISS
        if not swiss or self.add_prefix("auto_pair_next_round") in self.data:
            defaults["auto_pair_next_round"] = bool(
                swiss and self.cleaned_data.get("auto_pair_next_round")
            )
        if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
            defaults["knockout_format"] = self.cleaned_data["knockout_format"]
            defaults["third_place_match"] = self.cleaned_data["third_place_match"]
        # A form that lacks the staffing inputs (a stale tab) must not blank them.
        for name in ("referees_per_match", "referees_per_match_max"):
            if self.add_prefix(name) in self.data:
                defaults[name] = self.cleaned_data.get(name)
        if self._posted("seed_source_stage") and not self.fields["seed_source_stage"].disabled:
            # An unposted field keeps the stored source; an empty one clears it.
            defaults["seed_source_stage"] = self.cleaned_data.get("seed_source_stage")
        # The places this stage takes are derived (BRK-1 a) and stored on this (receiving) stage.
        if "takes_left_out" in self.fields and not self.fields["takes_left_out"].disabled:
            defaults["takes_left_out"] = bool(self.cleaned_data.get("takes_left_out"))
            places = self.derived_places(stage)
            if places is not None:
                defaults["takes_from_place"], defaults["takes_to_place"] = places
        if "seed_source_stage" in defaults and defaults["seed_source_stage"] is None:
            defaults.update(takes_to_place=None, takes_from_place=1, takes_left_out=False)
        SoccerStageConfig.objects.update_or_create(stage=stage, defaults=defaults)

    def derived_places(self, stage=None):
        """``(first, last)`` this stage takes from its source, derived from the knockout size
        and the "left out" tick; ``None`` for a stage that keeps what it has (not a knockout,
        not ticked, or without a source)."""
        from soccer.stages.intake import derive_places, earlier_cut

        cleaned = self.cleaned_data
        source = self._effective_source(cleaned)
        if source is None:
            return None
        left_out = bool(cleaned.get("takes_left_out"))
        knockout = cleaned.get("stage_type") == STAGE_TYPE_SINGLE_ELIM
        if not knockout and not left_out:
            return None
        size = cleaned.get("se_bracket_size") if knockout else None
        target = stage if stage is not None else self.instance
        return derive_places(size=size, left_out=left_out, earlier_to=earlier_cut(target, source))

    def _effective_source(self, cleaned):
        """The chosen source, or the stored one when the field was not posted."""
        if "seed_source_stage" not in self.fields:
            return None
        if self._posted("seed_source_stage") or self.fields["seed_source_stage"].disabled:
            return cleaned.get("seed_source_stage")
        config = getattr(self.instance, "soccer_config", None)
        return config.seed_source_stage if config is not None else None

    def _posted(self, name) -> bool:
        return name in self.fields and self.add_prefix(name) in self.data


class StageEntryForm(PinnedParentUniqueMixin, forms.ModelForm):
    """One StageEntry on the required ``stage``; ``team`` is fixed once the entry exists."""

    pinned_field = "stage"

    class Meta:
        model = StageEntry
        fields = ["team", "group", "seed"]
        widgets = {
            "team": PickList(single=True, group_by=team_league_group, label="Team"),
        }

    def __init__(self, *args, stage, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.stage = stage
        if self.instance.pk is not None:
            # Dropped (not disabled) so a tampered POST cannot swap the team.
            del self.fields["team"]
        else:
            self.fields["team"].queryset = (
                Team.objects.filter(league=stage.league)
                .select_related("league")
                .exclude(stage_entries__stage=stage)
                .order_by("name")
            )


def blank_if_none(value) -> str:
    return "" if value is None else str(value)


class StageEntryBulkForm(forms.ModelForm):
    """Inline group / seed of one entry (#374).

    ``orig_group`` / ``orig_seed`` carry the values the page was rendered with, so
    the view can tell "the host changed this" from "someone else changed it meanwhile".
    """

    orig_group = forms.CharField(required=False, widget=forms.HiddenInput)
    orig_seed = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = StageEntry
        fields = ["group", "seed"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        self.initial.setdefault("orig_group", blank_if_none(instance.group))
        self.initial.setdefault("orig_seed", blank_if_none(instance.seed))
        name = instance.team.name if instance.team_id else "entry"
        for field_name, label in (("group", "Group"), ("seed", "Seed")):
            widget = self.fields[field_name].widget
            widget.attrs.update(
                {"min": 0, "class": "form-control form-control-sm", "form": "bulk-form"}
            )
            widget.attrs["aria-label"] = f"{label} for {name}"
            self.fields[field_name].label = f"{label} ({name})"
        for field_name in ("orig_group", "orig_seed"):
            self.fields[field_name].widget.attrs["form"] = "bulk-form"

    conflict = False

    def _flag_invalid(self, names):
        """Mark the inputs ``is-invalid`` and point them at their (visually hidden) message."""
        for name in names:
            widget = self.fields[name].widget
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} is-invalid".strip()
            widget.attrs["aria-invalid"] = "true"
            widget.attrs["aria-describedby"] = f"{self[name].auto_id}_errors"

    def full_clean(self):
        super().full_clean()
        if self.is_bound:
            self._flag_invalid([name for name in ("group", "seed") if name in self.errors])

    def mark_conflict(self):
        """Highlight a row someone else changed since the page was rendered."""
        self.conflict = True
        self._flag_invalid(("group", "seed"))

    def changed_fields(self) -> list[str]:
        """The fields the host edited: submitted value differs from the rendered original."""
        return [
            name
            for name in ("group", "seed")
            if blank_if_none(self.cleaned_data.get(name))
            != (self.cleaned_data.get(f"orig_{name}") or "").strip()
        ]


class _BaseStageEntryBulkFormSet(forms.BaseModelFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        # The inputs sit in the team table, outside the one <form id="bulk-form">.
        form.fields["id"].widget.attrs["form"] = "bulk-form"


StageEntryBulkFormSet = forms.modelformset_factory(
    StageEntry,
    form=StageEntryBulkForm,
    formset=_BaseStageEntryBulkFormSet,
    extra=0,
    can_delete=False,
)
