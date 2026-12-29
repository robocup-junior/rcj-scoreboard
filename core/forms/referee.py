from django import forms
from django.utils.text import format_lazy
from django.utils.translation import gettext, ngettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.affiliation import (
    OrganizationsField,
    add_regions_fields,
    clean_regions_fields,
    regions_text,
)
from core.concurrency import ModelForm
from core.csv_io import MAX_ROWS, validate_upload_size
from core.ids import parse_pk
from core.models import League, Team
from core.notifications import optin
from core.web.widgets import PickList
from soccer.models import (
    Referee,
    RefereeLeagueEligibility,
    RefereePlanSettings,
    RefereeTeamConflict,
)
from soccer.referees.assignments import (
    conflicted_assignments,
    settle_affiliation_conflicts,
    update_conflicts,
)
from soccer.referees.experience import suggested_level
from soccer.referees.past_events import counts_for

CONFLICT_EDIT_HELP = _(
    "Teams this referee must not officiate, e.g. their own school's or a relative's team. "
    "Automatic scheduling never picks them for these teams' matches, and assigning them by hand "
    "asks for a confirmation. Unticking a team removes its conflict and deletes its reason too."
)
REASON_HELP = _("Optional. Only organizers and admins see this. Don't enter health or ID data.")
REASON_RECORDED = _("reason recorded")

# The confirm step's checkbox: its value lists the match pks the user saw (see
# ``referee/_unassign_confirm.html``), so a match assigned since then asks again.
UNASSIGN_FIELD = "unassign_matches"
UNASSIGN_STEP_FIELD = "unassign_step"


def conflict_team_choices(tournament, *, exclude=(), reasons=(), schools=True):
    """The tournament's soccer teams, grouped by league, for a conflict checkbox list.

    Teams in ``reasons`` (conflicts with a reason) say so, without the reason itself. The
    team's organizations (schools) and regions follow its name in brackets, so the search box
    finds them too; ``schools`` False leaves both out, for the volunteer application, which any
    signed-in account can open (a team's school and region are not public).
    """
    teams = (
        Team.objects.filter(league__tournament=tournament, league__league_type=League.Type.SOCCER)
        .exclude(pk__in=exclude)
        .select_related("league")
        .order_by("league__order", "league__abbrev", "name", "id")
    )
    groups: dict[str, list[tuple[int, str]]] = {}
    for team in teams:
        label = team.name
        if schools:
            schools_text = "; ".join(team.organizations)
            affiliation = [part for part in (schools_text, regions_text(team.regions)) if part]
            if affiliation:
                label = f"{label} ({', '.join(affiliation)})"
        if team.pk in reasons:
            label = f"{label} ({REASON_RECORDED})"
        groups.setdefault(team.league.name, []).append((team.pk, label))
    return list(groups.items())


def _choice_ids(choices) -> set[int]:
    return {value for _group, options in choices for value, _label in options}


class ConflictTeamsField(forms.TypedMultipleChoiceField):
    """Team checkboxes; ``also_valid`` ids (existing conflicts) pass without being offered.

    ``schools`` says whether the choices name the teams' schools (see
    :func:`conflict_team_choices`); the search label offers schools only then."""

    def __init__(self, *, schools=True, **kwargs):
        search_label = _("Find a team or school") if schools else _("Find a team")
        super().__init__(coerce=int, widget=PickList(search_label=search_label), **kwargs)
        self.also_valid: frozenset[str] = frozenset()

    def valid_value(self, value):
        return str(value) in self.also_valid or super().valid_value(value)


def conflict_teams_field(**kwargs):
    return ConflictTeamsField(**kwargs)


class UnassignConfirmMixin:
    """The confirm step for conflicts that unassign the referee from upcoming matches.

    The view calls :meth:`ask_unassign` with the ``UnassignNeedsConfirmation`` raised under
    the tournament lock and re-renders the form, which then lists the matches.
    """

    unassign_matches: tuple | list = ()
    unassign_affiliation = False

    def confirmed_unassign(self) -> set[int]:
        """Match pks of the ticked confirm box; empty when it was not ticked."""
        if not self.is_bound:
            return set()
        getlist = getattr(self.data, "getlist", None)
        raws = getlist(UNASSIGN_FIELD) if getlist else [self.data.get(UNASSIGN_FIELD) or ""]
        return {pk for raw in raws for part in raw.split(",") if (pk := parse_pk(part)) is not None}

    def ask_unassign(self, exc):
        self.unassign_matches = exc.matches
        self.unassign_affiliation = getattr(exc, "affiliation", False)
        self.unassign_ids = ",".join(str(match.pk) for match in exc.matches)
        self.unassign_referee_name = exc.referee.person.full_name
        self.unassign_retry = bool(self.data.get(UNASSIGN_STEP_FIELD))


def league_name(league) -> str:
    """The pick list's label: ``League.__str__`` appends the tournament, which the page names."""
    return league.name


def fold_wanted(cleaned_data) -> list:
    """Wanting a league implies being able to (R32): fold the wanted leagues into ``leagues`` of
    ``cleaned_data``, and return them."""
    wanted = list(cleaned_data.get("wanted_leagues") or [])
    can = list(cleaned_data.get("leagues") or [])
    cleaned_data["leagues"] = can + [league for league in wanted if league not in can]
    return wanted


class RefereeCardForm(UnassignConfirmMixin, ModelForm):
    """The Referee card of a person's page (``core.views.person_page.PersonUpdateView``): the
    referee record of a person, in the same ``<form>`` as the person's own fields (``prefix``
    ``referee``). Name, e-mail, notes, roles and account are the person's and stay with the
    person form; this one holds what only a referee has: the leagues they can and want to
    referee, organization and region, conflicts of interest, experience, past events, whether
    they are scheduled and whether they get schedule e-mails (at the person's e-mail).

    The view pins ``tournament`` and calls the ``sync_*`` methods after :meth:`save`, inside its
    transaction, under the tournament lock.
    """

    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=PickList(noun=pgettext_lazy("after a number", "leagues selected")),
        required=False,
        label=_("Can referee"),
        help_text=_("Leagues this referee may officiate."),
    )
    wanted_leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=PickList(noun=pgettext_lazy("after a number", "leagues selected")),
        required=False,
        label=_("Wants to referee"),
        help_text=_(
            "Leagues they would like to referee, a subset of the ones above (ticking one here "
            "also ticks it above). The planner prefers these and uses the others only when it "
            "has to."
        ),
    )

    organizations = OrganizationsField()

    notify = forms.BooleanField(
        required=False,
        label=_("Schedule emails"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    notify_consent = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        label=_("The referee agreed to receive schedule emails"),
        help_text=_(
            "Needs the sign-in email above. The referee can switch the emails off themselves."
        ),
    )

    conflict_teams = conflict_teams_field(
        required=False, label=_("Teams they must not referee"), help_text=CONFLICT_EDIT_HELP
    )

    class Meta:
        model = Referee
        fields = ["active", "experience_level", "past_events", "organizations"]
        labels = {"active": _("Active"), "experience_level": _("Experience level")}
        widgets = {"active": forms.CheckboxInput(attrs={"class": "form-check-input"})}

    def __init__(self, *args, tournament, recorded_by=None, **kwargs):
        kwargs.setdefault("prefix", "referee")
        super().__init__(*args, **kwargs)
        self._tournament = tournament
        self.recorded_by = recorded_by
        person = self.instance.person
        #: The person's e-mail: the stored one, until the view sets the posted one (the person
        #: form owns the field).
        self.email = (person.user.email if person.user_id else person.email).lower()
        email_now = self.email
        add_regions_fields(self, self.instance.regions or [])
        if self.instance.experience_level is None:
            # Not set yet: show what the volunteer's ticked past tournaments suggest.
            ticked = person.experience.count()
            suggested = suggested_level(ticked)
            if suggested is not None:
                self.initial["experience_level"] = suggested
                prefilled = ngettext(
                    "Prefilled with %(level)s from the %(n)s past tournament they "
                    "ticked; change it freely.",
                    "Prefilled with %(level)s from the %(n)s past tournaments they "
                    "ticked; change it freely.",
                    ticked,
                ) % {"level": suggested, "n": ticked}
                field = self.fields["experience_level"]
                field.help_text = f"{field.help_text} {prefilled}"
        self._had_past_events = self.instance.past_events is not None
        counts = counts_for(self.instance)
        self.fields["past_events"].widget.attrs["title"] = counts.hover
        if self.instance.past_events is None and counts.suggested is not None:
            self.initial["past_events"] = counts.suggested
        self.fields["past_events"].help_text = (
            gettext("Prefilled from our records and the volunteer's ticks: %(counts)s.")
            % {"counts": counts.hover}
            if counts.suggested is not None
            else self.fields["past_events"].help_text
        )
        self.fields["leagues"].queryset = tournament.leagues.order_by("order", "abbrev")
        self.fields["wanted_leagues"].queryset = self.fields["leagues"].queryset
        for name in ("leagues", "wanted_leagues"):
            self.fields[name].label_from_instance = league_name
        reasons = set(self.instance.conflicts.exclude(reason="").values_list("team_id", flat=True))
        self.fields["conflict_teams"].choices = conflict_team_choices(tournament, reasons=reasons)
        self.fields["leagues"].initial = list(self._eligible_league_ids())
        self.fields["wanted_leagues"].initial = list(
            self.instance.league_eligibilities.filter(wants=True).values_list(
                "league_id", flat=True
            )
        )
        self.fields["conflict_teams"].initial = sorted(self._conflict_team_ids())
        self.fields["notify"].initial = bool(
            email_now and optin.has_active_optin(tournament, email_now)
        )

    def token_values(self, obj):
        address = obj.person.user.email if obj.person.user_id else obj.person.email
        return {
            **super().token_values(obj),
            "regions": obj.regions,
            "leagues": list(
                obj.league_eligibilities.order_by("league_id").values_list("league_id", "wants")
            ),
            "conflict_teams": sorted(obj.conflicts.values_list("team_id", flat=True)),
            "schedule_emails": bool(address and optin.has_active_optin(self._tournament, address)),
        }

    def _eligible_league_ids(self):
        return self.instance.league_eligibilities.values_list("league_id", flat=True)

    def _conflict_team_ids(self) -> set[int]:
        return set(self.instance.conflicts.values_list("team_id", flat=True))

    def clean_wanted_leagues(self):
        return fold_wanted(self.cleaned_data)

    def clean_conflict_teams(self):
        return set(self.cleaned_data.get("conflict_teams") or ())

    def _clean_notify(self, cleaned):
        """Ticking "Schedule emails" needs an address and, for a new one, the consent tick."""
        if not cleaned.get("notify"):
            return
        if not self.email:
            self.add_error("notify", _("Schedule emails need the referee's sign-in email."))
        elif not optin.has_active_optin(self._tournament, self.email) and not cleaned.get(
            "notify_consent"
        ):
            self.add_error(
                "notify_consent",
                _("Tick that the referee agreed before switching schedule emails on."),
            )

    def record_notification_choice(self, referee):
        """After the referee row is saved: record or withdraw the consent (hosts only)."""
        if not self.email:
            return
        notify = bool(self.cleaned_data.get("notify"))
        if not notify and not self.fields["notify"].initial:
            return
        optin.apply_host_choice(
            self._tournament,
            self.email,
            notify=notify,
            recorded_by=self.recorded_by,
            note="Agreed to receive schedule emails (ticked on the referee card)",  # not translated
        )

    def clean(self):
        cleaned = super().clean()
        self.instance.regions = clean_regions_fields(self)
        self._clean_notify(cleaned)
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
                        _(
                            "Cannot remove eligibility for %(leagues)s: this "
                            "referee is still assigned to matches there. "
                            "Reassign those matches first."
                        ),
                        params={"leagues": ", ".join(blocked)},
                    ),
                )
        if self.instance.active and cleaned.get("active") is False and assignments.exists():
            self.add_error(
                "active",
                _(
                    "Cannot deactivate: this referee is still assigned to "
                    "matches. Reassign those matches first."
                ),
            )
        return cleaned

    def save(self, commit=True):
        # The stored affiliation, before this edit: what conflicted already stays confirmed.
        self._conflicts_before = conflicted_assignments(referee=self.instance)
        self.instance.tournament = self._tournament
        if (
            self.instance.person.user_id is not None
            and not self._had_past_events
            and self.cleaned_data.get("past_events") is None
        ):
            # A blank is filled from our records and the volunteer's ticks; never a number.
            self.instance.past_events = counts_for(self.instance).suggested
        return super().save(commit=commit)

    def sync_conflicts(self, referee):
        """Add the newly ticked teams (no reason) and drop the unticked ones.

        Conflicts with teams outside the offered choices are left alone. Raises
        ``UnassignNeedsConfirmation`` until the user confirms the unassignments.
        """
        selected = self.cleaned_data["conflict_teams"]
        offered = _choice_ids(self.fields["conflict_teams"].choices)
        existing = set(referee.conflicts.values_list("team_id", flat=True))
        update_conflicts(
            referee,
            add=selected - existing,
            remove=(existing - selected) & offered,
            unassign=self.confirmed_unassign(),
        )

    def sync_affiliation(self, referee):
        """Unassign the upcoming matches the new organization or region now conflicts with.

        Raises ``UnassignNeedsConfirmation`` until the host ticks the confirm box.
        """
        settle_affiliation_conflicts(
            self._conflicts_before, referee=referee, confirmed=self.confirmed_unassign()
        )

    def sync_eligibility(self, referee):
        """Diff the selected leagues against the referee's eligibility rows."""
        selected = {league.pk for league in self.cleaned_data["leagues"]}
        wanted = {league.pk for league in self.cleaned_data.get("wanted_leagues", ())}
        existing = {elig.league_id: elig for elig in referee.league_eligibilities.all()}
        for league_id in selected - set(existing):
            # get_or_create: a concurrent request may have inserted the pair already.
            RefereeLeagueEligibility.objects.get_or_create(
                referee=referee, league_id=league_id, defaults={"wants": league_id in wanted}
            )
        for league_id in set(existing) - selected:
            existing[league_id].delete()
        for league_id in selected & set(existing):
            row = existing[league_id]
            if row.wants != (league_id in wanted):
                row.wants = league_id in wanted
                row.save(update_fields=["wants"])


def conflict_reason_field(rows):
    return forms.CharField(
        required=False,
        label=_("Reason"),
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": rows}),
        help_text=REASON_HELP,
    )


class RefereeConflictReasonForm(ModelForm):
    reason = conflict_reason_field(rows=3)

    class Meta:
        model = RefereeTeamConflict
        fields = ["reason"]


class RefereeImportUploadForm(forms.Form):
    """Validates the upload only; the row cap is enforced by ``parse_referee_file``."""

    file = forms.FileField(
        label=_("CSV or JSON file"),
        help_text=format_lazy(
            _("UTF-8 CSV with a header row, or a JSON array. Max 1 MB, {rows} rows."),
            rows=MAX_ROWS,
        ),
    )

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith((".csv", ".json")):
            raise forms.ValidationError(_("Upload a CSV or JSON file (.csv or .json)."))
        return validate_upload_size(f)


class RefereePlanSettingsForm(ModelForm):
    """The referee planner's thresholds and weights (#382), one row per tournament."""

    class Meta:
        model = RefereePlanSettings
        fields = [
            "experienced_threshold",
            "very_experienced_threshold",
            "w_coverage",
            "w_experienced",
            "w_importance_grade",
            "w_importance_extra",
            "w_composition",
            "w_workload",
            "w_lunch",
            "w_long_run",
            "w_preference",
            "w_stability",
            "time_limit_seconds",
        ]
        labels = {
            "experienced_threshold": _("Experienced threshold"),
            "very_experienced_threshold": _("Very experienced threshold"),
            "time_limit_seconds": _("Time limit seconds"),
        }

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get("experienced_threshold")
        high = cleaned.get("very_experienced_threshold")
        if low is not None and high is not None and low > high:
            self.add_error(
                "very_experienced_threshold",
                _("Very experienced cannot start below the experienced level."),
            )
        return cleaned
