"""Forms for team events (#435). They validate and offer choices; every write is a service
call in ``core.team_events`` (tournament lock, archive re-check, audit)."""

import json
import zoneinfo

from django import forms
from django.urls import reverse

from core import audience as audience_module
from core.event_categories import categories_of, default_scheduling
from core.forms.audience import AudienceField
from core.forms.datetime import TournamentDateTimeField
from core.models import Field, StaffGrant, TournamentMembership, User, Volunteer
from core.numbering import natural_name_key
from core.team_event_models import AVOID, VENUE_KINDS, TeamEvent
from core.widgets import PickList


def staff_users_for(tournament):
    """People with an account who hold a role or host seat here, or volunteer here (a referee with a login is
    offered through the referee list instead)."""
    ids = set(StaffGrant.objects.filter(tournament=tournament).values_list("user_id", flat=True))
    ids |= set(
        TournamentMembership.objects.filter(tournament=tournament).values_list("user_id", flat=True)
    )
    ids |= set(
        Volunteer.objects.filter(tournament=tournament, user__isnull=False).values_list(
            "user_id", flat=True
        )
    )
    return User.objects.filter(pk__in=ids).order_by("email")


class _EventFormBase(forms.Form):
    """Shared choices: tables, referees and users of this tournament."""

    def _setup_common(self, tournament, leagues):
        self.tournament = tournament
        self.tz = zoneinfo.ZoneInfo(tournament.timezone)
        for name in ("starts_at", "ends_at", "start", "custom_start"):
            if name in self.fields:
                self.fields[name].tournament_timezone = self.tz
                self.fields[name].help_text = f"Local time in {tournament.timezone}."
        table_field = self.fields["tables"] if "tables" in self.fields else self.fields["field"]
        table_field.queryset = Field.objects.filter(tournament=tournament)
        if "tables" in self.fields:
            table_field.label_from_instance = lambda f: f.name
        else:
            table_field.choices = [
                ("", "No field"),
                *((f.pk, f.name) for f in sorted(tournament.fields.all(), key=natural_name_key)),
            ]
        if "audience" in self.fields:
            self.fields["audience"].bind(
                tournament, reverse("tournament:audience_preview", kwargs={"slug": tournament.slug})
            )


def _accept_legacy_kind(form):
    """A post that names one ``kind`` (links, older callers) is read as one ticked category."""
    if form.is_bound and "categories" not in form.data and form.data.get("kind"):
        form.data = form.data.copy()
        if hasattr(form.data, "setlist"):
            form.data.setlist("categories", [form.data["kind"]])
        else:
            form.data["categories"] = [form.data["kind"]]


def _set_categories(form, cleaned):
    """``kind`` is the first category in the list's order (the edited event's own primary one
    when it is still ticked); ``categories`` is the ticked keys in that order."""
    ticked = list(cleaned.get("categories") or [])
    order = [k for k, _ in form.fields["categories"].choices]
    ticked.sort(key=lambda k: order.index(k) if k in order else len(order))
    primary = getattr(form.event, "kind", None)
    if primary in ticked:
        ticked.remove(primary)
        ticked.insert(0, primary)
    cleaned["categories"] = ticked
    cleaned["kind"] = ticked[0] if ticked else None
    return cleaned["kind"]


def _check_scope_for(form, cleaned):
    """Only hosts may add an event for everyone. Anyone else must name a league, a discipline or
    teams (the referee sections and people name no league)."""
    a = cleaned.get("audience")
    if form.can_global or a is None or "audience" in form.errors:
        return
    leagues = list(form.tournament.leagues.all())
    named = audience_module.league_ids_in(a, leagues)
    if named is None or not (named or any(sec.get("teams") for sec in a.get("sections", ()))):
        form.add_error(
            "audience",
            "Choose Soccer, Rescue or OnStage, a league or teams: only organizers can add a calendar item for the "
            "whole tournament.",
        )


def _category_choices(tournament, *, venue=True, keep=None):
    """The tournament's event categories (P-C2); ``keep`` stays offered when an edited event
    carries a key that is no longer a category."""
    rows = categories_of(tournament, for_events=True)
    choices = [(c.key, c.label) for c in rows if venue or c.key not in VENUE_KINDS]
    if keep and keep not in {k for k, _ in choices}:
        choices.append((keep, keep.replace("_", " ").capitalize()))
    return choices


class _EventFields(_EventFormBase):
    """The fields of one event, shared by the Add events screen and the edit screen (the same
    screen with one item)."""

    name = forms.CharField(max_length=120)
    # MV-1 / MV-2: an event may have several Event categories. The first one in the list decides
    # colour and defaults (``kind``); ``categories`` holds all of them.
    categories = forms.MultipleChoiceField(
        label="Calendar item category",
        choices=(),
        initial=[TeamEvent.Kind.INTERVIEW],
        widget=PickList(noun="categories selected", rows=8),
        help_text="Tick every category that fits. The first one in the list gives the color and "
        "the defaults.",
    )
    scheduling = forms.ChoiceField(
        label="Scheduling",
        choices=[
            ("info", "Info only"),
            ("", "Normal"),
            ("try", "Try to avoid"),
            ("avoid", "Avoid"),
        ],
        required=False,
        widget=forms.RadioSelect,
        help_text="Info only: nobody is busy, nothing warns. Try to avoid: matches are scheduled here "
        "only with a warning. Avoid: nothing is scheduled here.",
    )
    place = forms.CharField(
        max_length=120,
        required=False,
        label="Location",
        help_text="Free text, e.g. Room B. Leave empty when the calendar item uses a field.",
    )
    tables = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        required=False,
        label="Fields",
        widget=PickList(noun="fields selected"),
        help_text="Only when the calendar item holds fields that matches use: each is then busy. Calendar items "
        "rarely span fields.",
    )
    audience = AudienceField()
    grid_after = forms.ChoiceField(
        choices=TeamEvent.GridAfter.choices,
        required=False,
        initial=TeamEvent.GridAfter.RESTART,
        label="After an Avoid",
        help_text="Avoid only: where the slot grid continues once it ends.",
    )
    custom_start = TournamentDateTimeField(required=False, label="Grid restarts at")
    staff = forms.CharField(
        max_length=200,
        required=False,
        label="Staff note",
        help_text="An extra label for staff only. Never shown to teams or the public.",
    )
    public = forms.BooleanField(
        required=False,
        label="Also show on the public calendar",
        help_text="And on the tournament page. The calendar item category gives the default; "
        "who it is told is set by publishing.",
    )
    status = forms.ChoiceField(
        choices=TeamEvent.Status.choices, initial="scheduled", required=False
    )


class EditEventForm(_EventFields):
    """The edit screen: the Add events screen with one item (P-C16'). There are no Day, Start or
    End fields: the event is dragged and resized on the calendar under the form, and
    ``items_json`` carries its one item back. The reminders rows are the shared ones
    (``evrem__value`` / ``evrem__unit`` before the start, ``evrem_at`` fixed times)."""

    items_json = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, tournament, leagues, can_global, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        _accept_legacy_kind(self)
        self.can_global = can_global
        self.event = event
        self._setup_common(tournament, leagues)
        self.fields["custom_start"].tournament_timezone = self.tz
        self.fields["custom_start"].help_text = f"Local time in {tournament.timezone}."
        self.fields["categories"].choices = _category_choices(
            tournament, keep=event.kind if event else None
        )
        self.fields["categories"].widget.attrs["data-scheduling-defaults"] = json.dumps(
            {c.key: c.default_scheduling for c in categories_of(tournament)}
        )
        self.item = None
        self.reminder_rows = None

    def clean(self):
        cleaned = super().clean()
        kind = _set_categories(self, cleaned)
        _check_scope_for(self, cleaned)
        from core import event_plan

        raw = cleaned.get("items_json") or ""
        try:
            parsed = json.loads(raw) if raw else []
        except ValueError:
            parsed = []
        try:
            items = event_plan.items_from_json(self.tournament, parsed)
        except event_plan.PlanError as exc:
            items = []
            self.add_error(None, str(exc))
        if len(items) != 1 and not self.errors:
            self.add_error(
                None, "The calendar item is not scheduled: drag it on the calendar first."
            )
        self.item = items[0] if len(items) == 1 else None
        ends = self.item["end"] if self.item else None
        if "public_present" not in self.data:
            cleaned.pop("public", None)  # not asked: the category's default or what it has
        if "scheduling" not in self.data:
            cleaned.pop("scheduling", None)
        scheduling = cleaned.get("scheduling", getattr(self.event, "scheduling", None))
        if scheduling is None:
            scheduling = default_scheduling(self.tournament, kind)
            cleaned["scheduling"] = scheduling
        if scheduling != AVOID:
            cleaned["grid_after"] = ""
        elif not cleaned.get("grid_after"):
            self.add_error("grid_after", "Choose where the grid continues after this block.")
        if cleaned.get("grid_after") != TeamEvent.GridAfter.CUSTOM:
            cleaned["custom_start"] = None
        elif not cleaned.get("custom_start"):
            self.add_error("custom_start", "Enter the time the grid restarts.")
        elif ends and cleaned["custom_start"] < ends:
            self.add_error("custom_start", "The grid cannot restart before the block ends.")
        if kind in VENUE_KINDS:
            cleaned["tables"] = []
        if "reminders_present" in self.data:
            from core import reminders, reminders_describe

            try:
                befores = reminders.parse_rows(self.data, "evrem")
                at = reminders_describe.parse_at(
                    [{"at": v} for v in self.data.getlist("evrem_at")], self.tz
                )
            except (reminders.ReminderError, reminders_describe.PanelError) as exc:
                self.add_error(None, str(exc))
            else:
                self.reminder_rows = (befores, at)
        return cleaned

    def service_data(self) -> dict:
        data = {k: v for k, v in self.cleaned_data.items() if k not in ("items_json", "tables")}
        tables = list(self.cleaned_data.get("tables") or [])
        data["fields"] = tables or list(self.item["tables"])
        data["starts_at"], data["ends_at"] = self.item["start"], self.item["end"]
        data["status"] = data.get("status") or TeamEvent.Status.SCHEDULED
        return data


class AddEventsForm(_EventFields):
    """The Add events screen (P-C16): one form for one event, several instances or a slot per
    team. There are no Day, Start or End fields: the "When" choice places the items, and they
    are dragged on the calendar under the form (``items_json`` carries them back)."""

    WHEN = [
        ("once", "Once"),
        ("multiple", "Multiple times"),
        ("per_team", "One slot per team"),
    ]

    status = None  # not on this screen
    custom_start = None
    grid_after = forms.ChoiceField(
        choices=[
            ("restart", "Restart the grid at the end of the Avoid calendar item"),
            ("keep", "Keep the day's rhythm"),
        ],
        required=False,
        initial="restart",
        label="After an Avoid",
        help_text="Avoid only: where the slot grid continues once it ends.",
    )
    when = forms.ChoiceField(label="When", choices=WHEN, initial="once", widget=forms.RadioSelect)
    length = forms.IntegerField(
        label="Length", min_value=1, max_value=480, initial=60, help_text="Minutes."
    )
    instances = forms.IntegerField(
        label="Instances", min_value=1, max_value=60, initial=2, required=False
    )
    skip_teams = forms.CharField(required=False, widget=forms.HiddenInput)
    items_json = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, tournament, leagues, can_global, **kwargs):
        super().__init__(*args, **kwargs)
        _accept_legacy_kind(self)
        self.can_global = can_global
        self.event = None
        self._setup_common(tournament, leagues)
        self.fields["categories"].choices = _category_choices(tournament)
        self.fields["categories"].widget.attrs["data-scheduling-defaults"] = json.dumps(
            {c.key: c.default_scheduling for c in categories_of(tournament)}
        )
        self.items = []

    def clean(self):
        cleaned = super().clean()
        _set_categories(self, cleaned)
        _check_scope_for(self, cleaned)
        if cleaned.get("when") == "multiple" and not cleaned.get("instances"):
            self.add_error("instances", "How many instances?")
        if cleaned.get("kind") in VENUE_KINDS:
            cleaned["tables"] = []
        raw = cleaned.get("items_json") or ""
        try:
            parsed = json.loads(raw) if raw else []
        except ValueError:
            parsed = []
        from core import event_plan

        try:
            self.items = event_plan.items_from_json(self.tournament, parsed)
        except event_plan.PlanError as exc:
            self.add_error(None, str(exc))
        if not self.items and not self.errors:
            self.add_error(
                None,
                "Nothing is scheduled yet: use Schedule the calendar items, then adjust them on the calendar.",
            )
        return cleaned

    def batch_data(self) -> dict:
        """The part of the batch every item shares, in the shape ``save_team_events`` wants."""
        c = self.cleaned_data
        data = {
            "name": c["name"],
            "kind": c["kind"],
            "categories": c["categories"],
            "place": c.get("place", ""),
            "staff": c.get("staff", ""),
            "audience": c["audience"],
        }
        if "scheduling" in self.data:
            data["scheduling"] = c.get("scheduling", "")
        else:
            data["scheduling"] = default_scheduling(self.tournament, c["kind"])
        data["grid_after"] = (
            (c.get("grid_after") or "restart") if data["scheduling"] == AVOID else ""
        )
        if "public_present" in self.data:
            data["public"] = bool(c.get("public"))
        return data
