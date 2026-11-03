"""Forms of the tournament setup wizard (#310). Every step calls the services of the
standalone pages, so a host can change anything later there."""

import datetime

from django import forms

from core.league_catalog import BY_KEY, CATALOG, catalog_entry_by_name
from core.models import _day_window_errors
from soccer.models import ScheduleTemplate


class LeaguesStepForm(forms.Form):
    """Which catalog leagues the tournament has, and the soccer slot and grid start for all.

    Unticking an existing league removes it, after a confirmation, when nothing hangs off it
    (the picker's rule: no teams, stage entries, matches or results; empty stages go with it). A league with data stays, its box locked,
    with a link to its delete page. ``use_shared`` is opt-in per league: a league with a slot
    length or grid start of its own keeps it unless its box is ticked.
    """

    leagues = forms.MultipleChoiceField(
        label="Leagues",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Tick the leagues this tournament runs. OnStage is coming later.",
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
            # Rescue leagues are offered, never pre-ticked.
            preticked = (
                {
                    k
                    for k in template.preticked
                    if BY_KEY[k].selectable and BY_KEY[k].league_type == "soccer"
                }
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


class DaysStepForm(forms.Form):
    """The daily playing hours and which of the template's event blocks to place."""

    day_starts_at = forms.TimeField(
        label="Day starts at",
        required=False,
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    )
    day_ends_at = forms.TimeField(
        label="Day ends at",
        required=False,
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        help_text="Both times or neither. Leagues can have hours of their own on their edit page.",
    )
    blocks = forms.MultipleChoiceField(
        label="Event blocks to add",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=(
            "Blocked periods stop auto-place; lunch is a soft window. Edit or remove them on "
            "the Event blocks page."
        ),
    )

    def __init__(self, *args, tournament, planned, **kwargs):
        super().__init__(*args, **kwargs)
        self.planned = {p.id: p for p in planned}
        todo = [p for p in planned if not p.exists]
        self.fields["blocks"].choices = [(p.id, p.label) for p in todo]
        if not self.is_bound:
            self.initial.update(
                day_starts_at=tournament.day_starts_at,
                day_ends_at=tournament.day_ends_at,
                blocks=[p.id for p in todo],
            )

    def clean(self):
        cleaned = super().clean()
        errors = _day_window_errors(cleaned.get("day_starts_at"), cleaned.get("day_ends_at"))
        for name, message in errors.items():
            self.add_error(name, message)
        return cleaned

    def chosen_blocks(self):
        return [self.planned[i] for i in self.cleaned_data["blocks"]]


class VenueStepForm(forms.Form):
    """Soccer tables in numbered batches, one batch per table type."""

    prefix = forms.CharField(
        label="Name",
        max_length=40,
        initial="Table",
        help_text='Tables are called "Table 1", "Table 2" and so on, numbered on from any that exist.',
    )
    tables_2v2 = forms.IntegerField(
        label="2v2 tables", min_value=0, max_value=60, initial=0, required=False
    )
    tables_1v1 = forms.IntegerField(
        label="1v1 tables", min_value=0, max_value=60, initial=0, required=False
    )
    fill_hours = forms.BooleanField(
        label="Give the new tables the daily hours on every day",
        required=False,
        help_text="Uses the hours of the leagues each table serves (or the tournament's).",
    )

    def __init__(self, *args, tournament, template, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.leagues_by_type = {
            kind: list(tournament.leagues.filter(league_type="soccer", table_type=kind))
            for kind in ("2v2", "1v1")
        }
        if not self.is_bound:
            prefix = (
                next((t.prefix for t in template.soccer.tables), "Table") if template else "Table"
            )
            self.initial.update(prefix=prefix, fill_hours=self._has_hours())
        self.existing = tournament.fields.count()

    def _has_hours(self) -> bool:
        t = self.tournament
        return t.time_window() is not None or any(lg.time_window() for lg in t.leagues.all())

    def clean_prefix(self):
        prefix = " ".join(self.cleaned_data["prefix"].split())
        if not prefix or prefix[-1].isdigit():
            raise forms.ValidationError("Use a name without a number, like Table.")
        return prefix

    def clean(self):
        cleaned = super().clean()
        for kind in ("2v2", "1v1"):
            count = cleaned.get(f"tables_{kind}") or 0
            if count and not self.leagues_by_type[kind]:
                self.add_error(
                    f"tables_{kind}",
                    f"No league of the tournament plays on {kind} tables yet. "
                    "Add one on the leagues step, or make these tables later on the Fields page.",
                )
        return cleaned


class PlansStepForm(forms.Form):
    """One stage plan per soccer league that has no stages yet, from the template's plan.

    Only leagues without stages are offered: a league that has some is left alone and links to its
    own page. "Expected teams" only sizes the Swiss rounds and is not stored.
    """

    def __init__(self, *args, tournament, leagues, **kwargs):
        super().__init__(*args, **kwargs)
        from soccer.format_suggestions import swiss_rounds_for

        self.leagues = []
        for league in leagues:
            teams = league.teams.count()
            use = forms.BooleanField(label=f"Plan {league.abbrev}", required=False, initial=True)
            expected = forms.IntegerField(
                label=f"Expected teams in {league.abbrev}",
                required=False,
                min_value=2,
                max_value=500,
                initial=teams if teams >= 2 else None,
                help_text="Only sizes the Swiss rounds below; it is not stored.",
            )
            rounds = forms.IntegerField(
                label=f"Swiss rounds in {league.abbrev}",
                required=False,  # asked for in clean(), and only for a league that is planned
                min_value=1,
                max_value=50,
                initial=swiss_rounds_for(teams) if teams >= 2 else 5,
            )
            self.fields[f"use_{league.pk}"] = use
            self.fields[f"expected_{league.pk}"] = expected
            self.fields[f"rounds_{league.pk}"] = rounds
            self.leagues.append(
                {
                    "league": league,
                    "use": self[f"use_{league.pk}"],
                    "expected": self[f"expected_{league.pk}"],
                    "rounds": self[f"rounds_{league.pk}"],
                }
            )

    def clean(self):
        from soccer.format_suggestions import swiss_rounds_for
        from soccer.models import max_rounds_for

        cleaned = super().clean()
        for row in self.leagues:
            pk = row["league"].pk
            n = cleaned.get(f"expected_{pk}") or row["league"].teams.count()
            rounds = cleaned.get(f"rounds_{pk}")
            if cleaned.get(f"use_{pk}") and not rounds and f"rounds_{pk}" not in self.errors:
                self.add_error(f"rounds_{pk}", "Enter the number of Swiss rounds.")
            elif cleaned.get(f"use_{pk}") and rounds and n >= 2 and rounds > max_rounds_for(n):
                self.add_error(
                    f"rounds_{pk}",
                    f"{n} teams can play at most {max_rounds_for(n)} Swiss rounds "
                    f"without a rematch (suggested: {swiss_rounds_for(n)}).",
                )
        return cleaned

    def chosen(self):
        """``[(league, swiss_rounds)]`` for the leagues to plan."""
        return [
            (row["league"], self.cleaned_data[f"rounds_{row['league'].pk}"])
            for row in self.leagues
            if self.cleaned_data.get(f"use_{row['league'].pk}")
        ]
