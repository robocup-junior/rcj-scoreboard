from django import forms
from django.contrib.auth import get_user_model

from core.affiliation import OrganizationsField, add_regions_fields, clean_regions_fields
from core.ids import parse_pk
from core.models import League, Person, Team
from core.notifications import optin
from core.people import default_roles
from core.people.default_roles import may_move_account, role_ticks
from core.people.service import (
    may_edit_roles,
    person_without_referee,
    referee_email_holder,
    review_drop_warning,
    set_account,
    set_status,
)
from core.teams.csv_import import MAX_ROWS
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

CONFLICT_HELP = (
    "Teams this referee must not officiate, e.g. their own school's or a relative's team. "
    "Automatic scheduling never picks them for these teams' matches, and assigning them by hand "
    "asks for a confirmation."
)
CONFLICT_EDIT_HELP = (
    f"{CONFLICT_HELP} Unticking a team removes its conflict and deletes its reason too."
)
REASON_HELP = "Optional. Only organizers and admins see this. Don't enter health or ID data."
REASON_RECORDED = "reason recorded"

# The confirm step's checkbox: its value lists the match pks the user saw (see
# ``referee/_unassign_confirm.html``), so a match assigned since then asks again.
UNASSIGN_FIELD = "unassign_matches"
UNASSIGN_STEP_FIELD = "unassign_step"


def conflict_team_choices(tournament, *, exclude=(), reasons=(), schools=True):
    """The tournament's soccer teams, grouped by league, for a conflict checkbox list.

    Teams in ``reasons`` (conflicts with a reason) say so, without the reason itself. The
    team's organizations (schools) follow its name, so the search box finds them too; ``schools``
    False leaves them out, for the volunteer application, which any signed-in account can open
    (a team's school and region are not public).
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
        if schools and team.organizations:
            label = f"{label} ({'; '.join(team.organizations)})"
        if team.pk in reasons:
            label = f"{label} ({REASON_RECORDED})"
        groups.setdefault(team.league.name, []).append((team.pk, label))
    return list(groups.items())


def _choice_ids(choices) -> set[int]:
    return {value for _group, options in choices for value, _label in options}


class ConflictTeamsField(forms.TypedMultipleChoiceField):
    """Team checkboxes; ``also_valid`` ids (existing conflicts) pass without being offered."""

    def __init__(self, **kwargs):
        super().__init__(
            coerce=int, widget=PickList(search_label="Find a team or school"), **kwargs
        )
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


class RefereeForm(UnassignConfirmMixin, forms.ModelForm):
    """A referee and its person: the person's name, notes (organizers only, as on the people
    form) and ``email`` (the sign-in email: an existing account is linked at once, otherwise
    when they first sign in), plus ``leagues`` (eligibility rows). A new referee whose email is
    a person's without a referee here becomes that person's referee.

    The view pins ``tournament`` and calls :meth:`sync_eligibility` after save,
    inside its transaction.
    """

    first_name = forms.CharField(max_length=100)
    last_name = forms.CharField(max_length=100)
    notes = forms.CharField(
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=Person._meta.get_field("notes").help_text,
    )

    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=PickList(noun="leagues selected"),
        required=False,
        label="Can referee",
        help_text="Leagues this referee may officiate.",
    )
    wanted_leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=PickList(noun="leagues selected"),
        required=False,
        label="Wants to referee",
        help_text=(
            "Leagues they would like to referee, a subset of the ones above (ticking one here "
            "also ticks it above). The planner prefers these and uses the others only when it "
            "has to."
        ),
    )
    email = forms.EmailField(
        required=False,
        label="Sign-in email",
        help_text=(
            "Optional. The referee's sign-in account is linked when they first sign in "
            "with this email, so they can see their own schedule. Leave blank to keep "
            "them unlinked."
        ),
    )

    organizations = OrganizationsField()

    notify = forms.BooleanField(required=False, label="Schedule emails")
    notify_consent = forms.BooleanField(
        required=False,
        label="The referee agreed to receive schedule emails",
        help_text="Needs the sign-in email above. The referee can switch the emails off themselves.",
    )

    conflict_teams = conflict_teams_field(
        required=False, label="Conflicts of interest", help_text=CONFLICT_EDIT_HELP
    )
    confirm_reviews = forms.BooleanField(
        required=False,
        label="Save anyway: they lose their document review assignments",
    )

    class Meta:
        model = Referee
        fields = [
            "first_name",
            "last_name",
            "active",
            "experience_level",
            "past_events",
            "organizations",
            "notes",
        ]

    def __init__(self, *args, tournament, recorded_by=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._tournament = tournament
        self.recorded_by = recorded_by
        self._linked_user = None
        self._match = None
        person = self.instance.person if self.instance.person_id else None
        self.email_before = ""
        # The person's notes are the organizers' (no recorder: scripts, tests).
        if recorded_by is not None and not may_edit_roles(recorded_by, tournament):
            del self.fields["notes"]
        if person is not None:
            self.email_before = (person.user.email if person.user_id else person.email).lower()
            self.initial.update(first_name=person.first_name, last_name=person.last_name)
            if "notes" in self.fields:
                self.initial["notes"] = person.notes
        add_regions_fields(self, self.instance.regions or [])
        if self.instance.pk is not None and self.instance.experience_level is None:
            # Not set yet: show what the volunteer's ticked past tournaments suggest.
            ticked = person.experience.count() if person else 0
            suggested = suggested_level(ticked)
            if suggested is not None:
                self.initial["experience_level"] = suggested
                self.fields["experience_level"].help_text += (
                    f" Prefilled with {suggested} from the {ticked} past tournaments they "
                    "ticked; change it freely."
                )
        self._had_past_events = self.instance.past_events is not None
        if self.instance.pk is not None:
            counts = counts_for(self.instance)
            self.fields["past_events"].widget.attrs["title"] = counts.hover
            if self.instance.past_events is None and counts.suggested is not None:
                self.initial["past_events"] = counts.suggested
            self.fields["past_events"].help_text = (
                f"Prefilled from our records and the volunteer's ticks: {counts.hover}."
                if counts.suggested is not None
                else self.fields["past_events"].help_text
            )
        self.fields["leagues"].queryset = tournament.leagues.order_by("order", "abbrev")
        self.fields["leagues"].label_from_instance = lambda league: league.name
        self.fields["wanted_leagues"].queryset = self.fields["leagues"].queryset
        self.fields["wanted_leagues"].label_from_instance = lambda league: league.name
        reasons = ()
        if self.instance.pk is not None:
            reasons = set(
                self.instance.conflicts.exclude(reason="").values_list("team_id", flat=True)
            )
        self.fields["conflict_teams"].choices = conflict_team_choices(tournament, reasons=reasons)
        if self.instance.pk is None:
            self.instance.tournament = tournament
            return
        self.fields["leagues"].initial = list(self._eligible_league_ids())
        self.fields["wanted_leagues"].initial = list(
            self.instance.league_eligibilities.filter(wants=True).values_list(
                "league_id", flat=True
            )
        )
        self.fields["conflict_teams"].initial = sorted(self._conflict_team_ids())
        if self.email_before:
            self.fields["email"].initial = self.email_before
        self.fields["notify"].initial = bool(
            self.fields["email"].initial
            and optin.has_active_optin(tournament, self.fields["email"].initial)
        )

    def _eligible_league_ids(self):
        return self.instance.league_eligibilities.values_list("league_id", flat=True)

    def _conflict_team_ids(self) -> set[int]:
        if self.instance.pk is None:
            return set()
        return set(self.instance.conflicts.values_list("team_id", flat=True))

    def clean_wanted_leagues(self):
        """Wanting a league implies being able to: fold it into ``leagues`` (R32)."""
        wanted = list(self.cleaned_data.get("wanted_leagues") or [])
        can = list(self.cleaned_data.get("leagues") or [])
        self.cleaned_data["leagues"] = can + [league for league in wanted if league not in can]
        return wanted

    def clean_conflict_teams(self):
        return set(self.cleaned_data.get("conflict_teams") or ())

    def clean_email(self):
        """The sign-in email; another person here with it (or its account) is refused, except a
        person without a referee whom a new referee joins (``_match``)."""
        email = (self.cleaned_data.get("email") or "").strip().lower()
        self._linked_user = None
        self._match = None
        if (
            self.instance.person_id is not None
            and email != self.email_before
            and self.recorded_by is not None
            and not may_move_account(self.recorded_by, self.instance.person)
        ):
            # Clearing the e-mail unlinks the account, which takes its roles' access away.
            raise forms.ValidationError(
                "This person holds roles you cannot give, so only an organizer can change "
                "their sign-in email."
            )
        if not email:
            if self.instance.person_id is None:
                # A new referee without an e-mail joins the person of their name (_save_person).
                self._refuse_join(
                    person_without_referee(
                        self._tournament,
                        self.cleaned_data.get("first_name", ""),
                        self.cleaned_data.get("last_name", ""),
                    )
                )
            return email
        self._linked_user = get_user_model().objects.filter(email__iexact=email).first()
        kind, other = referee_email_holder(
            self._tournament,
            email,
            self._linked_user,
            person_id=self.instance.person_id,
            new=self.instance.person_id is None,
        )
        if kind == "referee_account":
            raise forms.ValidationError(
                "That account is already linked to another referee in this tournament."
            )
        if kind == "referee_email":
            raise forms.ValidationError(
                "That sign-in email is already set on another referee in this "
                "tournament (%(name)s). Only one referee can use it.",
                params={"name": other.full_name},
            )
        if kind == "person":
            raise forms.ValidationError(
                "Another person in this tournament already uses that email or its sign-in "
                "account (%(name)s).",
                params={"name": other.full_name},
            )
        self._refuse_join(other)
        self._match = other  # "join", or nobody
        if other is None and self.instance.person_id is None and self.recorded_by is not None:
            # A new referee whose e-mail matched nobody joins the person of their name
            # (``_save_person``), who then gets this e-mail's account: the same gate as moving
            # an account.
            by_name = person_without_referee(
                self._tournament,
                self.cleaned_data.get("first_name", ""),
                self.cleaned_data.get("last_name", ""),
                email_less=True,
            )
            if by_name is not None and not may_move_account(self.recorded_by, by_name):
                raise forms.ValidationError(
                    "%(name)s holds roles you cannot give, so only an organizer can give them "
                    "a sign-in email.",
                    params={"name": by_name.full_name},
                )
        return email

    def _refuse_join(self, person):
        """A new referee joins ``person`` (their e-mail or name matched): the same gate as moving
        their account, so a committee cannot make a referee of someone holding roles it cannot
        give."""
        if (
            person is not None
            and self.recorded_by is not None
            and not may_move_account(self.recorded_by, person)
        ):
            raise forms.ValidationError(
                "%(name)s holds roles you cannot give, so only an organizer can make them a "
                "referee.",
                params={"name": person.full_name},
            )

    def _clean_notify(self, cleaned):
        """Ticking "Schedule emails" needs an address and, for a new one, the consent tick."""
        if not cleaned.get("notify") or "email" in self.errors:
            return
        email = cleaned.get("email")
        if not email:
            self.add_error("notify", "Schedule emails need the referee's sign-in email above.")
        elif not optin.has_active_optin(self._tournament, email) and not cleaned.get(
            "notify_consent"
        ):
            self.add_error(
                "notify_consent",
                "Tick that the referee agreed before switching schedule emails on.",
            )

    def record_notification_choice(self, referee):
        """After the referee row is saved: record or withdraw the consent (hosts only)."""
        email = self.cleaned_data.get("email") or ""
        if not email:
            return
        notify = bool(self.cleaned_data.get("notify"))
        if not notify and not self.fields["notify"].initial:
            return
        optin.apply_host_choice(
            self._tournament,
            email,
            notify=notify,
            recorded_by=self.recorded_by,
            note="Agreed to receive schedule emails (ticked on the referee form)",
        )

    # -- the roles the login link grants (U007) ------------------------------------
    @property
    def roles_shown(self) -> bool:
        """The posted form carried the role tick list (older posts leave the default)."""
        return self.is_bound and bool(self.data.get("grant_roles_shown"))

    @property
    def chosen_roles(self) -> list | None:
        """The ticked roles this actor may give, or None when the tick list was not posted."""
        if not self.roles_shown or self.recorded_by is None:
            return None
        return default_roles.chosen_roles(
            self.data.getlist("grant_roles"), self._tournament, self.recorded_by
        )

    @property
    def role_ticks(self):
        """The tick list for the template: the posted choice, the person's permission roles, or
        the default."""
        if self.is_bound and self.roles_shown:
            ticked = self.data.getlist("grant_roles")
        else:
            held = (
                list(
                    self.instance.person.assignments.exclude(role__permission="").values_list(
                        "role__permission", flat=True
                    )
                )
                if self.instance.person_id
                else []
            )
            ticked = held or None  # None: the tournament's default roles
        return role_ticks(self._tournament, self.recorded_by, ticked=ticked)

    @property
    def email_set(self) -> bool:
        """The save gives the person a new sign-in email: the moment the ticked roles are given."""
        email = self.cleaned_data.get("email") or ""
        return bool(email) and email != self.email_before

    def _clean_account_change(self, cleaned):
        """A save that leaves the person without their sign-in account (a cleared e-mail, or
        one with no account yet) drops the review assignments their reviewer roles gave it: only
        with ``confirm_reviews`` ticked. Another existing account takes them over."""
        person = self.instance.person if self.instance.person_id else None
        if person is None or person.user_id is None or "email" in self.errors:
            return
        if cleaned.get("email") and self._linked_user is not None:
            return
        warning = review_drop_warning(person)
        if warning and not cleaned.get("confirm_reviews"):
            self.add_error(
                "confirm_reviews", f"{warning} Tick the box to save anyway, or keep the e-mail."
            )

    def clean(self):
        cleaned = super().clean()
        self.instance.regions = clean_regions_fields(self)
        self._clean_notify(cleaned)
        self._clean_account_change(cleaned)
        if self.instance.pk is None:
            return cleaned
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

    def save(self, commit=True):
        # The stored affiliation, before this edit: what conflicted already stays confirmed.
        self._conflicts_before = (
            conflicted_assignments(referee=self.instance) if self.instance.pk else {}
        )
        self.instance.tournament = self._tournament
        self.instance.person = self._save_person()
        if (
            self.instance.person.user_id is not None
            and not self._had_past_events
            and self.cleaned_data.get("past_events") is None
        ):
            # A blank is filled from our records and the volunteer's ticks; never a number.
            self.instance.past_events = counts_for(self.instance).suggested
        return super().save(commit=commit)

    def _save_person(self) -> Person:
        """Write the person's fields. Never create an account here: an existing one is linked
        now (looked up again, it may have signed up since clean() ran); otherwise
        ``core.people.service.link_people`` links the person at their first sign-in. A blank email
        unlinks. A new referee whose e-mail matched nobody joins the person of their name
        (``person_without_referee``), who keeps their name: one without an e-mail or account
        when the referee has an e-mail (which they get), else anyone, keeping theirs."""
        data = self.cleaned_data
        email = data.get("email") or ""
        person = self.instance.person if self.instance.person_id else self._match
        by_name = None
        if person is None:
            person = by_name = person_without_referee(
                self._tournament, data["first_name"], data["last_name"], email_less=bool(email)
            )
        if person is None:
            person = Person(
                tournament=self._tournament,
                status=Person.Status.APPROVED,
                league_type=League.Type.SOCCER,
            )
        if "notes" in self.fields:
            notes = data.get("notes") or ""
            if self.instance.person_id is None and person.notes:
                notes = f"{person.notes}\n\n{notes}" if notes else person.notes
            person.notes = notes
        if by_name is None:
            person.first_name, person.last_name = data["first_name"], data["last_name"]
        if by_name is not None and not email:
            person.save()
        else:
            person.email = email
            account = (
                get_user_model().objects.filter(email__iexact=email).first() if email else None
            )
            person.save()
            # The account follows the email; the person's roles stay, their reviewer rows move.
            set_account(person, account)
        # An existing referee wins over an old application or a decline.
        set_status(person, Person.Status.APPROVED, by=self.recorded_by)
        return person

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
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": rows}),
        help_text=REASON_HELP,
    )


class RefereeConflictAddForm(UnassignConfirmMixin, forms.Form):
    """Add conflicts with several teams at once; ``reason`` exists only for hosts.

    Teams that already have a conflict are not offered but still accepted, so a repeated
    submit is a no-op instead of an error.
    """

    teams = conflict_teams_field(label="Teams", help_text=CONFLICT_HELP)
    reason = conflict_reason_field(rows=2)

    def __init__(self, *args, referee, can_see_reasons, **kwargs):
        super().__init__(*args, **kwargs)
        self.referee = referee
        existing = set(referee.conflicts.values_list("team_id", flat=True))
        self.fields["teams"].choices = conflict_team_choices(referee.tournament, exclude=existing)
        self.fields["teams"].also_valid = frozenset(str(pk) for pk in existing)
        if not can_see_reasons:
            del self.fields["reason"]

    def clean_teams(self):
        return set(self.cleaned_data["teams"])

    def save(self):
        update_conflicts(
            self.referee,
            add=self.cleaned_data["teams"],
            reason=self.cleaned_data.get("reason", ""),
            unassign=self.confirmed_unassign(),
        )


class RefereeConflictReasonForm(forms.ModelForm):
    reason = conflict_reason_field(rows=3)

    class Meta:
        model = RefereeTeamConflict
        fields = ["reason"]


class RefereeImportUploadForm(forms.Form):
    """Validates the upload only; the row cap is enforced by ``parse_referee_file``."""

    file = forms.FileField(
        label="CSV or JSON file",
        help_text=f"UTF-8 CSV with a header row, or a JSON array. Max 1 MB, {MAX_ROWS} rows.",
    )

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith((".csv", ".json")):
            raise forms.ValidationError("Upload a CSV or JSON file (.csv or .json).")
        if f.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.", params={"size": f.size}
            )
        return f


class RefereePlanSettingsForm(forms.ModelForm):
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

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get("experienced_threshold")
        high = cleaned.get("very_experienced_threshold")
        if low is not None and high is not None and low > high:
            self.add_error(
                "very_experienced_threshold",
                "Very experienced cannot start below the experienced level.",
            )
        return cleaned
