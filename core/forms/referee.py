import datetime
import zoneinfo

from django import forms
from django.utils import timezone as dj_timezone

from core.models import League
from soccer.models import Referee, RefereeAvailability, RefereeLeagueEligibility


class RefereeForm(forms.ModelForm):
    """Roster details of a referee, plus ``leagues`` (eligibility rows).

    Who is a referee, their name and their login account come from their volunteer
    record (``core.builtin_roles``); this form only edits what the roster adds. The view
    calls :meth:`sync_eligibility` after save, inside its transaction.
    """

    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text="Leagues this referee may officiate.",
    )

    class Meta:
        model = Referee
        fields = ["active", "position", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["leagues"].queryset = tournament.leagues.order_by("order", "abbrev")
        self.fields["leagues"].initial = list(self._eligible_league_ids())

    def _eligible_league_ids(self):
        return self.instance.league_eligibilities.values_list("league_id", flat=True)

    def clean(self):
        cleaned = super().clean()
        # MatchReferee.clean() only checks eligibility / active at assignment
        # time, so dropping either here would strand the referee on scheduled
        # matches. self.instance still holds the stored values during clean().
        assignments = self.instance.match_assignments
        if "leagues" in cleaned:
            selected = {league.pk for league in cleaned["leagues"]}
            removed = set(self._eligible_league_ids()) - selected
            blocked = sorted(
                set(
                    assignments.filter(match__stage__league_id__in=removed).values_list(
                        "match__stage__league__abbrev", flat=True
                    )
                )
            )
            if blocked:
                self.add_error(
                    "leagues",
                    forms.ValidationError(
                        "Cannot remove eligibility for %(leagues)s: this "
                        "referee is still assigned to matches there. "
                        "Reassign those matches first.",
                        params={"leagues": ", ".join(blocked)},
                    ),
                )
        if self.instance.active and cleaned.get("active") is False and assignments.exists():
            self.add_error(
                "active",
                "Cannot deactivate: this referee is still assigned to "
                "matches. Reassign those matches first.",
            )
        return cleaned

    def sync_eligibility(self, referee):
        """Diff the selected leagues against the referee's eligibility rows."""
        selected = {league.pk for league in self.cleaned_data["leagues"]}
        existing = {elig.league_id: elig for elig in referee.league_eligibilities.all()}
        for league_id in selected - set(existing):
            # get_or_create: a concurrent request may have inserted the pair already.
            RefereeLeagueEligibility.objects.get_or_create(referee=referee, league_id=league_id)
        for league_id in set(existing) - selected:
            existing[league_id].delete()


class RefereeAvailabilityForm(forms.ModelForm):
    """Date + time inputs combined into aware datetimes in the tournament timezone.

    ``end_date`` (blank = same day) lets overnight / multi-day windows round-trip.
    Out-of-range windows are rejected by ``RefereeAvailability.clean()``, which
    runs in ``_post_clean`` once the datetimes are set on the instance.
    """

    date = forms.DateField(label="Start date", widget=forms.DateInput(attrs={"type": "date"}))
    starts_at = forms.TimeField(label="Start time", widget=forms.TimeInput(attrs={"type": "time"}))
    end_date = forms.DateField(
        label="End date",
        required=False,
        help_text="Leave blank for a same-day window.",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    ends_at = forms.TimeField(label="End time", widget=forms.TimeInput(attrs={"type": "time"}))

    class Meta:
        model = RefereeAvailability
        fields: list[str] = []

    def __init__(self, *args, referee, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.referee = referee
        self._tz = zoneinfo.ZoneInfo(referee.tournament.timezone)
        if self.instance.pk is not None:
            local_start = self.instance.starts_at.astimezone(self._tz)
            local_end = self.instance.ends_at.astimezone(self._tz)
            self.initial.setdefault("date", local_start.date())
            self.initial.setdefault("starts_at", local_start.time())
            self.initial.setdefault("end_date", local_end.date())
            self.initial.setdefault("ends_at", local_end.time())

    def _aware(self, date, time):
        return dj_timezone.make_aware(datetime.datetime.combine(date, time), self._tz)

    def clean(self):
        cleaned = super().clean()
        date = cleaned.get("date")
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if date and starts_at and ends_at:
            start_dt = self._aware(date, starts_at)
            end_dt = self._aware(cleaned.get("end_date") or date, ends_at)
            if end_dt <= start_dt:
                raise forms.ValidationError({"ends_at": "End must be after start."})
            self.instance.starts_at = start_dt
            self.instance.ends_at = end_dt
        return cleaned
