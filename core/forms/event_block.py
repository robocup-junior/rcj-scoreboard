from django import forms

from core.models import EventBlock


class EventBlockForm(forms.ModelForm):
    """Create or edit a block. Hosts may leave the league empty (every league); a committee
    may only pick leagues it can edit, so it cannot create or reach a global block."""

    class Meta:
        model = EventBlock
        fields = [
            "name",
            "public",
            "date",
            "starts_at",
            "ends_at",
            "kind",
            "league",
            "grid_after",
            "custom_start",
        ]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "ends_at": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "custom_start": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "public": forms.CheckboxInput(attrs={"role": "switch"}),
        }
        help_texts = {
            "public": (
                "Public: shown on public schedules and in team calendar feeds. "
                "Lunch and blocked periods always appear in team feeds."
            ),
        }
        labels = {
            "public": "Public",
            "league": "Applies to",
            "grid_after": "After a blocked period",
            "custom_start": "Grid restarts at",
        }

    def __init__(self, *args, tournament, leagues, can_global, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tournament = tournament
        self._tournament = tournament
        self.can_global = can_global
        league_field = self.fields["league"]
        league_field.queryset = tournament.leagues.filter(pk__in=[lg.pk for lg in leagues])
        league_field.required = not can_global
        league_field.empty_label = "Every league" if can_global else None
        grid = self.fields["grid_after"]
        grid.required = False
        grid.choices = [c for c in grid.choices if c[0]]  # no blank entry
        if not self.instance.pk:
            self.initial.setdefault("grid_after", EventBlock.GridAfter.RESTART)
            self.initial.setdefault("date", tournament.start_date)

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        if kind != EventBlock.Kind.BLOCKED:
            cleaned["grid_after"] = ""
        if cleaned.get("grid_after") != EventBlock.GridAfter.CUSTOM:
            cleaned["custom_start"] = None
        if kind == EventBlock.Kind.BLOCKED and not cleaned.get("grid_after"):
            self.add_error("grid_after", "Choose where the grid continues after this block.")
        league = cleaned.get("league")
        if league is None and not self.can_global and "league" not in self.errors:
            self.add_error("league", "Choose a league: only hosts can add blocks for every league.")
        if kind == EventBlock.Kind.LUNCH and cleaned.get("date") and not self.errors:
            clash = EventBlock.objects.filter(
                tournament=self._tournament,
                kind=EventBlock.Kind.LUNCH,
                date=cleaned["date"],
                league=league,
            ).exclude(pk=self.instance.pk)
            if clash.exists():
                where = league.abbrev if league else "all leagues"
                self.add_error("kind", f"There is already a lunch window on this day for {where}.")
        return cleaned

    def save(self, commit=True):
        # A hand edit of an imported block keeps the edit: the feed stops overwriting it and
        # flags upstream changes instead (#411). "Re-sync this block" clears the flag.
        if self.instance.pk and self.instance.source_id and self.changed_data:
            self.instance.locally_edited = True
        return super().save(commit=commit)
