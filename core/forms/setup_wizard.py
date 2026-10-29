"""Forms of the tournament setup wizard (#310). Every step calls the services of the
standalone pages, so a host can change anything later there."""

import datetime

from django import forms

from core.league_catalog import BY_KEY, CATALOG, catalog_entry_by_name
from soccer.models import ScheduleTemplate


class LeaguesStepForm(forms.Form):
    """Which catalog leagues the tournament has, and the soccer slot and grid start for all.

    Unticking an existing league removes it, after a confirmation, when nothing hangs off it
    (the picker's rule: no teams, stages or fields). A league with data stays, its box locked,
    with a link to its delete page. ``use_shared`` is opt-in per league: a league with a slot
    length or grid start of its own keeps it unless its box is ticked.
    """

    leagues = forms.MultipleChoiceField(
        label="Leagues",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Tick the leagues this tournament runs. The others are coming later.",
    )
    slot_minutes = forms.IntegerField(
        label="Soccer slot length (minutes)",
        min_value=1,
        max_value=600,
        help_text=(
            "The time one match reserves on its field, buffer included. One value for every "
            "soccer league; a league can have its own later."
        ),
    )
    grid_start = forms.TimeField(
        label="Soccer grid start",
        required=False,
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        help_text=(
            "When the first slot of each day starts. Leave blank to start at the earliest "
            "opening of a field."
        ),
    )
    use_shared = forms.MultipleChoiceField(
        label="Leagues with their own slot or grid start",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Tick a league to drop its own values and use the ones above.",
    )

    def __init__(self, *args, tournament, template, existing, locked, own_values, **kwargs):
        """``existing``: catalog key -> the tournament's league; ``locked``: catalog key -> why
        that league cannot be removed here; ``own_values``: league pk -> label for leagues that
        override the slot length or grid start."""
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.existing_leagues = dict(existing)
        self.locked = dict(locked)
        self.existing = set(existing)
        selectable = [e for e in CATALOG if e.selectable]
        self.fields["leagues"].choices = [(e.key, f"{e.name} ({e.abbrev})") for e in selectable]
        schedule: ScheduleTemplate = tournament.schedule_template
        if not self.is_bound:
            # Only what the picker can create today; the template may list leagues still to come.
            preticked = (
                {k for k in template.preticked if BY_KEY[k].selectable}
                if template and not self.existing
                else set()
            )
            self.initial["leagues"] = sorted(self.existing | preticked)
            self.initial["slot_minutes"] = int(
                schedule.default_match_duration.total_seconds() // 60
            )
            self.initial["grid_start"] = schedule.grid_anchor
        self.fields["use_shared"].choices = [(str(pk), label) for pk, label in own_values.items()]
        self.coming_soon = [e for e in CATALOG if not e.selectable]

    def clean_leagues(self):
        ticked = set(self.cleaned_data["leagues"])
        if unknown := ticked - set(BY_KEY):
            raise forms.ValidationError(f"Unknown league: {', '.join(sorted(unknown))}.")
        # A locked box is disabled, so never posted: those leagues stay. In catalog order, so
        # leagues are created (and numbered) the way the picker does.
        ticked |= set(self.locked)
        return [e.key for e in CATALOG if e.key in ticked]

    @property
    def removals(self) -> list[str]:
        """Catalog keys of existing leagues the host unticked (a locked one never is)."""
        chosen = set(self.cleaned_data["leagues"])
        return [e.key for e in CATALOG if e.key in self.existing and e.key not in chosen]

    @property
    def rows(self) -> list[dict]:
        """The league checkboxes for the template: entry, ticked, the existing league, lock."""
        if self.is_bound:
            ticked = set(self.data.getlist("leagues"))
        else:
            ticked = set(self.initial["leagues"])
        return [
            {
                "entry": e,
                "checked": e.key in ticked or e.key in self.locked,
                "league": self.existing_leagues.get(e.key),
                "locked": self.locked.get(e.key, ""),
            }
            for e in CATALOG
            if e.selectable
        ]

    def clean_grid_start(self):
        value = self.cleaned_data["grid_start"]
        return value.replace(second=0, microsecond=0) if value else None

    @property
    def slot(self) -> datetime.timedelta:
        return datetime.timedelta(minutes=self.cleaned_data["slot_minutes"])


def existing_catalog_leagues(leagues) -> dict:
    """Catalog key -> the tournament's league for it, matched like the picker (key, then name)."""
    found = {}
    for league in leagues:
        key = league.catalog_key if league.catalog_key in BY_KEY else None
        if key is None:
            entry = catalog_entry_by_name(league.name, league.league_type)
            key = entry.key if entry else None
        if key is not None:
            found.setdefault(key, league)
    return found
