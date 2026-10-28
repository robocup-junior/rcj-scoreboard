import zoneinfo

from django import forms

from core.forms.team import PinnedParentUniqueMixin
from core.models import Field, League
from soccer.models import FieldAvailability, Match

ANY_LEAGUE = "any"
LISTED_LEAGUES = "listed"

# Blocking matches named in the refusal before "and N more".
BLOCKING_MATCHES_SHOWN = 10


class FieldForm(PinnedParentUniqueMixin, forms.ModelForm):
    """Name, short name and the leagues that play on the field.

    ``scope`` picks "any league" (stored as an empty ``leagues`` set, see
    ``Field.usable_by``) or the ticked ``leagues``. On create from a league's
    page that league is pre-ticked. Taking a league away from a field that
    still has that league's unplayed matches on it is refused: those matches
    would sit on a field their own league can no longer pick or see.
    """

    pinned_field = "tournament"

    scope = forms.ChoiceField(
        label="Leagues that play here",
        choices=[
            (ANY_LEAGUE, "Any league, including leagues added later"),
            (LISTED_LEAGUES, "Only the leagues ticked below"),
        ],
        widget=forms.RadioSelect,
    )
    leagues = forms.ModelMultipleChoiceField(
        label="Leagues",
        queryset=League.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
    )

    class Meta:
        model = Field
        fields = ["name", "short_name"]

    def __init__(self, *args, league, **kwargs):
        super().__init__(*args, **kwargs)
        self.league = league
        if self.instance.pk is None:
            self.instance.tournament = league.tournament
            current = [league.pk]
        else:
            current = list(self.instance.leagues.values_list("pk", flat=True))
        self.fields["leagues"].queryset = League.objects.filter(
            tournament_id=self.instance.tournament_id
        ).order_by("order", "name")
        self.fields["leagues"].label_from_instance = lambda lg: f"{lg.name} ({lg.abbrev})"
        self.fields["scope"].initial = LISTED_LEAGUES if current else ANY_LEAGUE
        self.fields["leagues"].initial = current
        if self.instance.pk is not None:
            self.fields["leagues"].help_text = (
                f"Unticking {league.abbrev} takes this field off {league.abbrev}'s Fields "
                "page; it stays listed for the leagues still ticked."
            )

    def clean(self):
        cleaned = super().clean()
        scope = cleaned.get("scope")
        leagues = cleaned.get("leagues")
        if scope is None or leagues is None:
            return cleaned
        if scope == ANY_LEAGUE and leagues:
            self.add_error(
                "leagues",
                "You chose Any league and also ticked leagues. Untick them, "
                "or choose Only the leagues ticked below.",
            )
        elif scope == LISTED_LEAGUES and not leagues:
            self.add_error("leagues", "Tick at least one league, or choose Any league.")
        elif self.instance.pk is not None:
            self._refuse_removal_with_pending_matches()
        return cleaned

    def chosen_leagues(self) -> list[League]:
        """The leagues to store: empty for Any league."""
        if self.cleaned_data["scope"] == ANY_LEAGUE:
            return []
        return list(self.cleaned_data["leagues"])

    def removed_leagues(self) -> list[League]:
        """Leagues that could use the field before and can't after this edit."""
        if self.instance.pk is None:
            return []
        tournament_leagues = self.fields["leagues"].queryset
        before = list(self.instance.leagues.all()) or list(tournament_leagues)
        after = self.chosen_leagues() or list(tournament_leagues)
        return [lg for lg in before if lg not in after]

    def blocking_matches(self):
        """Unplayed matches on this field whose league this edit removes."""
        removed = self.removed_leagues()
        if not removed:
            return Match.objects.none()
        return (
            Match.objects.filter(
                field=self.instance,
                stage__league__in=removed,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            .select_related("stage__league")
            .order_by("scheduled_start", "code")
        )

    def _refuse_removal_with_pending_matches(self):
        matches = list(self.blocking_matches())
        if not matches:
            return
        tz = zoneinfo.ZoneInfo(self.instance.tournament.timezone)
        labels = [_match_label(m, tz) for m in matches[:BLOCKING_MATCHES_SHOWN]]
        if len(matches) > len(labels):
            labels.append(f"and {len(matches) - len(labels)} more")
        abbrevs = sorted({m.stage.league.abbrev for m in matches})
        leagues = ", ".join(abbrevs)
        self.add_error(
            "leagues",
            f"{leagues} still {'has' if len(abbrevs) == 1 else 'have'} {len(matches)} "
            f"unplayed match{'' if len(matches) == 1 else 'es'} on this field: "
            f"{', '.join(labels)}. Move {'it' if len(matches) == 1 else 'them'} to another "
            f"field in the schedule first, or keep {leagues} ticked.",
        )

    def save(self, commit=True):
        field = super().save(commit=commit)
        if commit:
            field.leagues.set(self.chosen_leagues())
        else:
            self.save_m2m = lambda: field.leagues.set(self.chosen_leagues())
        return field


def _match_label(match, tz) -> str:
    if match.scheduled_start is None:
        return f"{match.code} (no kickoff yet)"
    return f"{match.code} ({match.scheduled_start.astimezone(tz):%a %d %b %H:%M})"


class FieldAvailabilityForm(forms.ModelForm):
    """A date outside the tournament range is a non-blocking entry in ``warnings``."""

    class Meta:
        model = FieldAvailability
        fields = ["date", "starts_at", "ends_at"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, field, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings: list[str] = []
        self.instance.field = field
        self._tournament = field.tournament

    def clean(self):
        cleaned = super().clean()
        self.warnings = []
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if starts_at and ends_at and ends_at <= starts_at:
            raise forms.ValidationError({"ends_at": "End time must be after start time."})
        date = cleaned.get("date")
        t = self._tournament
        if date and not (t.start_date <= date <= t.end_date):
            self.warnings.append(
                f"Date {date.isoformat()} is outside the tournament window "
                f"({t.start_date.isoformat()} - {t.end_date.isoformat()}). "
                "The window will still be saved."
            )
        return cleaned
