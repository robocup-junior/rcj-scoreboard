"""The stage form and the forms for a stage's team entries."""

from django import forms
from django.db import transaction

from core.concurrency import ModelForm, TokenFormMixin, field_tokens, token_matches
from core.forms.team import PinnedParentUniqueMixin
from core.models import Stage, StageEntry, Team
from core.web.widgets import PickOne, team_league_group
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


#: The stage name's explanation, on the stage form and the wizard's Stages step.
STAGE_NAME_HELP = (
    "A stage is one phase of the league, such as Swiss or knockout; "
    "its rounds are created inside it."
)


class StageForm(ModelForm):
    """Stage name + type, plus the type's value on the one-to-one ``SoccerStageConfig``.

    It edits a stage that exists. Only the config field matching ``stage_type`` is
    required; ``save()`` writes it and nulls the other two.
    """

    stage_type = forms.ChoiceField(
        choices=_STAGE_TYPE_CHOICES,
        widget=PickOne("Stage type", attrs={"data-stage-type-select": ""}),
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
        widget=PickOne("Knockout starts with"),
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
        widget=PickOne("Teams come from"),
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

    def token_values(self, obj):
        config = getattr(obj, "soccer_config", None)
        return {
            **super().token_values(obj),
            "soccer_settings": config
            and {
                field.name: field.value_from_object(config)
                for field in config._meta.concrete_fields
            },
            # The picker comes and goes with the stage order; a page without it posts no source.
            "teams_come_from": "seed_source_stage" in self.fields,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._set_up_source()
        name = self.fields["name"]
        name.help_text = STAGE_NAME_HELP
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
        if self.instance.matches.exists():
            # The bracket was generated with this value; changing it needs an unfreeze.
            third = self.fields["third_place_match"]
            third.disabled = True
            third.help_text = "Fixtures exist; delete all matches of this stage to change this."

    def _set_up_source(self):
        """ "Teams come from [earlier stage], top N": only when the league has an earlier stage."""
        candidates = self.instance.league.stages.filter(
            league_app="soccer", order__lt=self.instance.order
        ).order_by("order")
        if not candidates.exists():
            del self.fields["seed_source_stage"], self.fields["takes_left_out"]
            return
        self.fields["seed_source_stage"].queryset = candidates
        config = getattr(self.instance, "soccer_config", None)
        source = config.seed_source_stage if config is not None else None
        if source is not None:
            self.initial.setdefault("seed_source_stage", source.pk)
            self.initial.setdefault("takes_left_out", config.takes_left_out)
        if self.instance.matches.exists():
            # Seeded from this source already: changing it needs an unfreeze.
            for name in ("seed_source_stage", "takes_left_out"):
                self.fields[name].disabled = True
            self.fields[
                "seed_source_stage"
            ].help_text = "Fixtures exist; delete all matches of this stage to change this."

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("takes_left_out") and not cleaned.get("seed_source_stage"):
            self.add_error("takes_left_out", "Choose the stage the teams come from first.")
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

    def _check_swiss_rounds_feasible(self, swiss_rounds):
        # Only checkable once the stage has >= 2 active entries; before that the
        # fixture generator is the gate, as in SoccerStageConfig.clean().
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
        defaults["auto_pair_next_round"] = (
            stage.stage_type == STAGE_TYPE_SWISS and self.cleaned_data["auto_pair_next_round"]
        )
        if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
            defaults["knockout_format"] = self.cleaned_data["knockout_format"]
            defaults["third_place_match"] = self.cleaned_data["third_place_match"]
        for name in ("referees_per_match", "referees_per_match_max"):
            defaults[name] = self.cleaned_data[name]
        source = self.fields.get("seed_source_stage")
        if source is not None and not source.disabled:
            defaults["seed_source_stage"] = self.cleaned_data["seed_source_stage"]
            defaults["takes_left_out"] = self.cleaned_data["takes_left_out"]
            # The places this stage takes are derived and stored on this (receiving) stage.
            if (places := self.derived_places(stage)) is not None:
                defaults["takes_from_place"], defaults["takes_to_place"] = places
            if defaults["seed_source_stage"] is None:
                defaults.update(takes_to_place=None, takes_from_place=1, takes_left_out=False)
        SoccerStageConfig.objects.update_or_create(stage=stage, defaults=defaults)

    def derived_places(self, stage):
        """``(first, last)`` this stage takes from its source, derived from the knockout size
        and the "left out" tick; ``None`` for a stage that keeps what it has (not a knockout,
        not ticked, or without a source)."""
        from soccer.stages.intake import derive_places, earlier_cut

        cleaned = self.cleaned_data
        source = cleaned.get("seed_source_stage")
        if source is None:
            return None
        left_out = bool(cleaned.get("takes_left_out"))
        knockout = cleaned.get("stage_type") == STAGE_TYPE_SINGLE_ELIM
        if not knockout and not left_out:
            return None
        size = cleaned.get("se_bracket_size") if knockout else None
        return derive_places(size=size, left_out=left_out, earlier_to=earlier_cut(stage, source))


class StageEntryForm(PinnedParentUniqueMixin, ModelForm):
    """One StageEntry on the required ``stage``; ``team`` is fixed once the entry exists."""

    pinned_field = "stage"

    class Meta:
        model = StageEntry
        fields = ["team", "group", "seed"]
        widgets = {
            "team": PickOne("Team", group_by=team_league_group),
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


class StageEntryBulkForm(TokenFormMixin, forms.ModelForm):
    """Inline group / seed of one entry.

    Its token holds a digest per field as the page showed it, so the view can tell "the host
    changed this" (the posted value lost that digest) from "someone else changed it meanwhile"
    (the stored value lost it). The view checks the edited fields under the stage lock
    (``stale_fields``): a row nobody edited on this page never blocks the others.
    """

    EDITABLE = ("group", "seed")
    use_version = False
    check_in_clean = False

    class Meta:
        model = StageEntry
        fields = ["group", "seed"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = self.instance
        name = instance.team.name if instance.team_id else "entry"
        for field_name, label in (("group", "Group"), ("seed", "Seed")):
            widget = self.fields[field_name].widget
            widget.attrs.update({"min": 0, "form": "bulk-form"})
            widget.attrs["aria-label"] = f"{label} for {name}"
            self.fields[field_name].label = f"{label} ({name})"
        if self.token_field in self.fields:  # an id outside the stage's rows has none
            self.fields[self.token_field].widget.attrs["form"] = "bulk-form"

    conflict = False

    def _flag_invalid(self, names):
        """Mark the inputs invalid and point them at their (visually hidden) message."""
        for name in names:
            widget = self.fields[name].widget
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

    def _shown(self) -> dict:
        """The posted token by field; empty for a page that posted none (every field counts
        as edited, and as changed meanwhile)."""
        return self.posted_parts(self._parts(self.instance)) or {}

    def changed_fields(self) -> list[str]:
        """The fields the host edited: the submitted value is not the one the page showed."""
        shown = self._shown()
        posted = field_tokens(self.instance, {n: self.cleaned_data.get(n) for n in self.EDITABLE})
        return [name for name in self.EDITABLE if shown.get(name) != posted[name]]

    def stale_fields(self, row, fields) -> list[str]:
        """Of ``fields``, those ``row`` (as stored now) no longer holds as the page showed."""
        shown, current = self._shown(), self._parts(row)
        return [name for name in fields if not token_matches(current[name], shown.get(name))]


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
