import datetime
import zoneinfo

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone as dj_timezone

from core.models import League
from soccer.models import (
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
)


class RefereeForm(forms.ModelForm):
    """Create or edit a referee plus its league eligibility.

    ``tournament`` is passed by the view as a constructor kwarg, not as
    a form field: a hidden field would be tamperable via devtools, and
    view-level assignment is the authoritative boundary. The tournament
    is pinned on ``self.instance`` at ``__init__`` (create only — on
    edit the instance already carries its tournament FK).

    The ``leagues`` field is a UI proxy for ``RefereeLeagueEligibility``
    rows: its queryset is scoped to the tournament's leagues, and on
    edit its initial value reflects the referee's existing
    eligibilities. The form does NOT write eligibility rows in
    ``save()`` (a ``ModelForm`` only knows about the Referee row);
    instead the view calls :meth:`sync_eligibility` inside its
    transaction after saving the referee.
    """

    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text="Leagues this referee may officiate.",
    )

    email = forms.EmailField(
        required=False,
        label="Login email",
        help_text=(
            "Optional. Links this referee to a login account so they can "
            "see their own schedule. Leave blank to keep them unlinked."
        ),
    )

    class Meta:
        model = Referee
        fields = ["first_name", "last_name", "active", "position", "notes"]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        if tournament is None:
            # Programmer error — the view is wired wrong. TypeError,
            # not ValidationError, mirrors the required-kwarg contract
            # used by the availability / stage-entry forms.
            raise TypeError("RefereeForm requires tournament=")
        self._tournament = tournament
        self._linked_user = None
        # Only pin the tournament on create. On edit the referee already
        # carries its tournament FK; rewriting it would silently hijack
        # a referee into the wrong tournament.
        if self.instance.pk is None:
            self.instance.tournament = tournament
        self.fields["leagues"].queryset = tournament.leagues.order_by("order", "abbrev")
        if self.instance.pk is not None:
            self.fields["leagues"].initial = list(
                self.instance.league_eligibilities.values_list("league_id", flat=True)
            )
        if self.instance.pk is not None and self.instance.user_id is not None:
            self.fields["email"].initial = self.instance.user.email

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        self._linked_user = None
        if email:
            User = get_user_model()
            existing = User.objects.filter(email__iexact=email).first()
            if existing is not None:
                clash = (
                    Referee.objects.filter(tournament=self._tournament, user=existing)
                    .exclude(pk=self.instance.pk or 0)
                    .exists()
                )
                if clash:
                    raise forms.ValidationError(
                        "That account is already linked to another referee in this tournament."
                    )
                self._linked_user = existing
        return email

    def clean(self):
        cleaned = super().clean()
        # Refuse to drop a league's eligibility while the referee is still
        # assigned to matches in that league: MatchReferee.clean() only
        # checks eligibility at assignment time, so removing it here would
        # silently leave an ineligible referee on already-scheduled matches.
        if self.instance.pk is not None and "leagues" in cleaned:
            selected = {league.pk for league in cleaned["leagues"]}
            existing = set(self.instance.league_eligibilities.values_list("league_id", flat=True))
            removed = existing - selected
            if removed:
                blocked = (
                    self.instance.match_assignments.filter(match__stage__league_id__in=removed)
                    .values_list("match__stage__league__abbrev", flat=True)
                    .distinct()
                )
                blocked = sorted(set(blocked))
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
        # Symmetrically, refuse to deactivate a referee who still has match
        # assignments: MatchReferee.clean() rejects inactive referees only at
        # assignment time, so flipping active=False here would strand them on
        # already-scheduled matches. self.instance.active is still the stored
        # value at clean() time (ModelForm assigns cleaned data in _post_clean).
        if (
            self.instance.pk is not None
            and self.instance.active
            and cleaned.get("active") is False
            and self.instance.match_assignments.exists()
        ):
            self.add_error(
                "active",
                forms.ValidationError(
                    "Cannot deactivate: this referee is still assigned to "
                    "matches. Reassign those matches first."
                ),
            )
        return cleaned

    def save(self, commit=True):
        email = self.cleaned_data.get("email", "")
        if not email:
            self.instance.user = None
        else:
            User = get_user_model()
            user = self._linked_user or User.objects.filter(email__iexact=email).first()
            if user is None:
                user = User.objects.create_user(email=email)
            self.instance.user = user
        return super().save(commit=commit)

    def sync_eligibility(self, referee):
        """Diff selected leagues against existing eligibility rows.

        Creates rows for newly-selected leagues and deletes rows for
        deselected ones. Idempotent: re-running with the same selection
        is a no-op. Errors are NOT swallowed — a failed create/delete
        propagates so the view's transaction rolls back.
        """
        selected = {league.pk for league in self.cleaned_data["leagues"]}
        existing = {elig.league_id: elig for elig in referee.league_eligibilities.all()}
        existing_ids = set(existing)
        for league_id in selected - existing_ids:
            # get_or_create (not create) so a concurrent request that already
            # inserted the same (referee, league) pair is a no-op here rather
            # than a unique-constraint IntegrityError (host-facing 500).
            RefereeLeagueEligibility.objects.get_or_create(referee=referee, league_id=league_id)
        for league_id in existing_ids - selected:
            existing[league_id].delete()


class RefereeAvailabilityForm(forms.ModelForm):
    """Create or edit one referee availability window.

    The model stores aware ``starts_at`` / ``ends_at`` DateTimeFields,
    but the UI presents a ``date`` + ``starts_at`` (time) + ``ends_at``
    (time) trio for *UI* parity with ``VenueAvailabilityForm`` — the
    field/model binding differs (venue stores date + naive times; this
    form combines the trio into the model's aware DateTimeFields in the
    TOURNAMENT'S timezone via zoneinfo + ``make_aware`` at clean time).

    Unlike ``VenueAvailabilityForm`` (whose model permits out-of-range
    windows and only warns), ``RefereeAvailability.clean()`` *rejects* a
    window that falls entirely outside the tournament's date range. We
    therefore leave that check to the model — combining the date/time
    fields onto ``self.instance`` lets ``ModelForm._post_clean`` run the
    model's ``clean()`` and surface its range error as a form error,
    rather than a save-time crash. No warning path: out-of-range here is
    a hard error, not a "save anyway".

    ``end_date`` is optional and defaults to ``date`` so the common
    same-day window stays a three-field form. It exists because the model
    stores two independent datetimes and admits multi-day / overnight
    windows: without an end date, editing such a window (e.g. one created
    in the admin) would derive ``ends_at`` from the *start* date and
    silently truncate the window. The end/start comparison is therefore
    on the combined datetimes, not the bare times, so an overnight
    window (``end_date`` = next day, earlier clock time) is valid.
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
        # The date/time inputs are not model fields; the datetime fields
        # are written in ``clean()``. Declaring no model fields keeps the
        # ModelForm from binding the raw aware DateTimeFields to widgets.
        fields: list[str] = []

    def __init__(self, *args, referee, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.referee = referee
        self._tournament = referee.tournament
        self._tz = zoneinfo.ZoneInfo(self._tournament.timezone)
        # On edit, decompose the stored aware instants back into the
        # date/time fields, converted to the tournament timezone. end_date
        # is always populated so a multi-day window round-trips intact.
        if self.instance.pk is not None:
            local_start = self.instance.starts_at.astimezone(self._tz)
            local_end = self.instance.ends_at.astimezone(self._tz)
            self.initial.setdefault("date", local_start.date())
            self.initial.setdefault("starts_at", local_start.time())
            self.initial.setdefault("end_date", local_end.date())
            self.initial.setdefault("ends_at", local_end.time())

    def clean(self):
        cleaned = super().clean()
        date = cleaned.get("date")
        end_date = cleaned.get("end_date") or date  # same-day when blank
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if date and starts_at and ends_at:
            # Combine onto the instance so the model's clean() (range
            # check) runs in _post_clean and surfaces as a form error.
            start_dt = dj_timezone.make_aware(datetime.datetime.combine(date, starts_at), self._tz)
            end_dt = dj_timezone.make_aware(datetime.datetime.combine(end_date, ends_at), self._tz)
            # Compare the combined datetimes (not the bare times) so an
            # overnight window with an earlier end clock time is accepted.
            if end_dt <= start_dt:
                raise forms.ValidationError({"ends_at": "End must be after start."})
            self.instance.starts_at = start_dt
            self.instance.ends_at = end_dt
        return cleaned
