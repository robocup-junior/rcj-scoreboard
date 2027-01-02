"""The tournament's schedule template form, edited in whole minutes."""

import datetime

from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.forms.league import set_league_overrides
from core.models import League
from soccer.models import ScheduleTemplate


class ScheduleTemplateForm(ModelForm):
    """Edits the tournament's existing template (created by signal) in whole minutes."""

    default_match_duration_minutes = forms.IntegerField(
        min_value=1,
        label=_("Default slot length (minutes)"),
        help_text=_(
            "The time each match reserves on its field, including setup, half-time and a buffer. "
            "Applied to matches with no slot length of their own; also drives referee "
            "availability checks and automatic scheduling."
        ),
    )
    default_period_duration_minutes = forms.IntegerField(
        min_value=1,
        label=_("Period duration (minutes)"),
        help_text=_(
            "Length of one referee-app play period; a match runs two of "
            "these plus a half-time break in between."
        ),
    )
    default_half_time_duration_minutes = forms.IntegerField(
        min_value=0,
        label=_("Half-time duration (minutes)"),
        help_text=_("Referee-app break between the two periods."),
    )
    grid_anchor = forms.TimeField(
        required=False,
        label=_("Grid start (all leagues)"),
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        help_text=_(
            "When the first slot of each playing day starts; later slots follow every slot "
            "length. Blank: the earliest opening of a field the league can use that day. "
            "A league can have its own start."
        ),
    )
    apply_grid_anchor_to_leagues = forms.BooleanField(
        required=False,
        label=_("Set this start on every soccer league now"),
        help_text=_("Replaces any league-specific start, so all leagues share one grid."),
    )
    # An unchecked box is absent from a POST, so a stale tab without the conflict-rule
    # checkboxes would read as "all off". The marker says the checkboxes were on the page.
    conflict_rules_shown = forms.CharField(required=False, widget=forms.HiddenInput, initial="1")
    DURATION_FIELDS = {
        "default_match_duration": "default_match_duration_minutes",
        "default_period_duration": "default_period_duration_minutes",
        "default_half_time_duration": "default_half_time_duration_minutes",
    }

    token_extra_fields = tuple(DURATION_FIELDS)

    #: The "Warnings" section of the page, in order (``templates/tournament/schedule_settings.html``).
    WARNING_LABELS = {
        "rest_threshold_minutes": _("Minimum rest before match (minutes)"),
        "transition_minutes": _("Transition between a team's other items"),
    }

    CONFLICT_RULE_FIELDS = (
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
    )

    field_order = [
        "default_match_duration_minutes",
        "default_period_duration_minutes",
        "default_half_time_duration_minutes",
        "grid_anchor",
        "apply_grid_anchor_to_leagues",
        "referees_per_match",
        "rest_threshold_minutes",
        "transition_minutes",
        "referees_per_match_max",
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
        "rest_suggest_candidates",
        "rest_spread_evenly",
        "rest_prefer_low_stakes",
        "autoplace_enabled",
        "conflict_rules_shown",
    ]

    class Meta:
        model = ScheduleTemplate
        fields = [
            "grid_anchor",
            "referees_per_match",
            "rest_threshold_minutes",
            "transition_minutes",
            "referees_per_match_max",
            "conflict_rule_recorded",
            "conflict_rule_organization",
            "conflict_rule_region",
            "rest_suggest_candidates",
            "rest_spread_evenly",
            "rest_prefer_low_stakes",
            "autoplace_enabled",
        ]
        labels = {"rest_threshold_minutes": _("Minimum rest before match (minutes)")}
        help_texts = {
            "rest_threshold_minutes": _(
                "The shortest time a team gets between the end of one match and the start of its "
                "next. Schedule automatically keeps to it. Placing a match closer by hand gives a "
                "warning that you can override. The same time warns when a match is moved or "
                "published to start sooner than this from now. 0 turns the warnings off."
            ),
            "autoplace_enabled": _(
                "When on, automatic scheduling may schedule this tournament's "
                "matches. Turn off to schedule every match manually."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Preserve settings when an older form omits the newly added referee count.
        if self.is_bound and "referees_per_match" not in self.data:
            self.data = self.data.copy()
            self.data["referees_per_match"] = self.instance.referees_per_match
        if self.is_bound and "conflict_rules_shown" not in self.data:
            self.data = self.data.copy()
            for name in self.CONFLICT_RULE_FIELDS:
                if getattr(self.instance, name):
                    self.data[name] = "on"
                else:
                    self.data.pop(name, None)
        if self.is_bound and "referees_per_match_max" not in self.data:
            self.data = self.data.copy()
            if self.instance.referees_per_match_max is not None:
                self.data["referees_per_match_max"] = self.instance.referees_per_match_max
        for name in ("rest_threshold_minutes", "transition_minutes"):
            if self.is_bound and name not in self.data:
                self.data = self.data.copy()
                self.data[name] = getattr(self.instance, name)
        for attr, name in self.DURATION_FIELDS.items():
            self.fields[name].initial = self._stored_minutes(attr)
        # Labels live here, not on the model: a verbose_name change would make a migration.
        for name, label in self.WARNING_LABELS.items():
            self.fields[name].label = label

    def _stored_minutes(self, attr):
        return round(getattr(self.instance, attr).total_seconds() / 60)

    def _duration(self, attr):
        """The stored value while its minute input is untouched, so sub-minute values survive."""
        minutes = self.cleaned_data[self.DURATION_FIELDS[attr]]
        if minutes == self._stored_minutes(attr):
            return getattr(self.instance, attr)
        return datetime.timedelta(minutes=minutes)

    def clean(self):
        # The DB enforces slot >= 2 * period + half_time and a model ``clean`` does not
        # run for these non-model fields, so mirror it for a friendly error.
        cleaned = super().clean()
        least, most = cleaned.get("referees_per_match"), cleaned.get("referees_per_match_max")
        if least is not None and most is not None and most < least:
            self.add_error("referees_per_match_max", _("The maximum cannot be below the minimum."))
        if all(cleaned.get(name) is not None for name in self.DURATION_FIELDS.values()):
            slot = self._duration("default_match_duration")
            period = self._duration("default_period_duration")
            half_time = self._duration("default_half_time_duration")
            live_clock = 2 * period + half_time
            if slot < live_clock:
                raise forms.ValidationError(
                    _(
                        "Match slot (%(slot)s min) must fit the live play "
                        "clock: 2 periods + half-time = %(clock)s min."
                    )
                    % {
                        "slot": f"{slot.total_seconds() / 60:g}",
                        "clock": f"{live_clock.total_seconds() / 60:g}",
                    }
                )
        return cleaned

    def save(self, commit=True):
        for attr in self.DURATION_FIELDS:
            setattr(self.instance, attr, self._duration(attr))
        if not commit:
            return super().save(commit=False)
        with transaction.atomic():
            template = super().save(commit=True)
            if self.cleaned_data.get("apply_grid_anchor_to_leagues"):
                leagues = League.objects.filter(
                    tournament=template.tournament, league_type=League.Type.SOCCER
                )
                # Cleared, not copied: every league then follows the tournament's start, as the
                # league form's box of the same name leaves them.
                for league in leagues:
                    set_league_overrides(league, grid_anchor=None)
        return template
