"""Forms for team events (#435). They validate and offer choices; every write is a service
call in ``core.team_events.writes`` (tournament lock, archive re-check, audit)."""

import json
import zoneinfo

from django import forms
from django.urls import reverse
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core import audience_readers
from core.concurrency import Stale, TokenFormMixin
from core.fields import locations
from core.forms.audience import AudienceField
from core.forms.datetime import TournamentDateTimeField
from core.models import Field, Person, Team, TournamentMembership, User
from core.numbering import natural_name_key
from core.people import audience as people_audience
from core.people import seats as people
from core.team_events.categories import categories_of, default_scheduling
from core.team_events.models import AVOID, SCHEDULING_CHOICES, VENUE_KINDS, TeamEvent
from core.web.widgets import PickList, team_league_group


def staff_users_for(tournament):
    """People with an account who hold a role or host seat here, or volunteer here (a referee with a login is
    offered through the referee list instead)."""
    ids = set(
        TournamentMembership.objects.filter(tournament=tournament).values_list("user_id", flat=True)
    )
    ids |= set(
        Person.objects.filter(
            tournament=tournament, user__isnull=False, status=Person.Status.APPROVED
        ).values_list("user_id", flat=True)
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
                self.fields[name].help_text = gettext("Local time in %(timezone)s.") % {
                    "timezone": tournament.timezone
                }
        table_field = self.fields["tables"] if "tables" in self.fields else self.fields["field"]
        table_field.queryset = Field.objects.filter(tournament=tournament)
        if "tables" in self.fields:
            table_field.queryset = locations.for_item_picker(tournament)
            table_field.label_from_instance = lambda f: f.name
        else:
            table_field.choices = [
                ("", gettext("No location")),
                *((f.pk, f.name) for f in sorted(tournament.fields.all(), key=natural_name_key)),
            ]
        if "audience" in self.fields:
            self.fields["audience"].bind(
                tournament, reverse("tournament:audience_preview", kwargs={"slug": tournament.slug})
            )
            self.fields["audience"].widget.live_label = gettext("This will tell:")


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
    named = audience_readers.league_ids_in(a, leagues)
    if named is None or not (named or any(sec.get("teams") for sec in a.get("sections", ()))):
        form.add_error(
            "audience",
            gettext(
                "Choose Soccer, Rescue or OnStage, a league or teams: only organizers can add a "
                "calendar item for the whole tournament."
            ),
        )


def _category_choices(tournament, *, venue=True, keep=None):
    """The tournament's event categories (P-C2); ``keep`` stays offered when an edited event
    carries a key that is no longer a category."""
    rows = categories_of(tournament, for_events=True)
    choices = [(c.key, c.shown) for c in rows if venue or c.key not in VENUE_KINDS]
    if keep and keep not in {k for k, _ in choices}:
        choices.append((keep, keep.replace("_", " ").capitalize()))
    return choices


def _values(data, name) -> list:
    """A posted list from a ``QueryDict`` or a plain dict (tests, callers in code)."""
    if hasattr(data, "getlist"):
        return list(data.getlist(name))
    value = data.get(name, [])
    return list(value) if isinstance(value, list | tuple) else [value]


class _PeopleRows:
    """The People section (#553): one pick list per role, listing the people who hold it; the
    roles a category needs come first. Posted as ``person`` = ``role|person key`` with
    ``people_present``; fewer people than a category needs is allowed and shows as missing. The
    people picked are named in the audience (they have the item on their schedule) and carry
    their role (``staff_roles`` in the service data)."""

    def _setup_people(self, event=None):
        tournament = self.tournament
        self.people_needs = {
            c.key: people.needs_of(c) for c in categories_of(tournament, for_events=True)
        }
        roles = {}
        for needs in self.people_needs.values():
            for need in needs:
                roles.setdefault(need["role"], need["label"])
        for role, label in people.any_role(tournament):
            roles.setdefault(role, label)
        self.people_offers = people.offers(tournament, roles)
        self.people = None
        self.people_initial = []
        if event is not None and event.pk:
            seated = [
                (role, person)
                for role, person in people.event_people(tournament, [event.pk])[event.pk]
                if role
            ]
            for role, person in seated:
                # Seated but no longer offered (the role was taken away, a referee set
                # inactive, the need renamed): still shown as picked, so an edit keeps them.
                roles.setdefault(role, people.role_label(role))
                offered = self.people_offers.setdefault(role, [])
                if person.key not in {p.key for p in offered}:
                    offered.append(person)
            self.people_initial = [(role, person.key) for role, person in seated]
            if not self.is_bound and self.initial.get("audience") is not None:
                # The seated people are edited in their rows, not in the audience tree.
                self.initial["audience"] = people_audience.without_people(
                    self.initial["audience"], [key for _role, key in self.people_initial]
                )
        self.people_role_choices = list(roles.items())

    def _posted_people(self) -> list[tuple[str, str]]:
        """``(role, person key)`` of the ticked ``person`` boxes (``role|key``)."""
        # Split on the first "|": role keys are slugs or dotted built-ins, never holding one.
        return [
            tuple(value.split("|", 1)) for value in _values(self.data, "person") if "|" in value
        ]

    def _clean_people(self):
        if "people_present" not in self.data:
            return
        labels = dict(self.people_role_choices)
        everyone = {p.key: p for offered in self.people_offers.values() for p in offered}
        picked, seen = [], set()
        for role, key in self._posted_people():
            if not key:
                continue
            name = everyone[key].name if key in everyone else gettext("That person")
            if role not in self.people_offers:
                self.add_error(None, gettext("Choose the role of %(name)s.") % {"name": name})
                continue
            offered = {p.key: p for p in self.people_offers[role]}
            if key not in offered:
                text = gettext("%(name)s does not hold the role %(role)s.")
                self.add_error(None, text % {"name": name, "role": labels[role]})
                continue
            if key in seen:
                self.add_error(None, gettext("%(name)s is picked twice.") % {"name": name})
                continue
            seen.add(key)
            picked.append((role, offered[key]))
        self.people = picked

    def _with_people(self, data: dict) -> dict:
        if self.people is None:
            return data
        data["audience"] = people_audience.with_people(
            data["audience"], [p for _r, p in self.people]
        )
        data["staff_roles"] = {p.key: role for role, p in self.people}
        return data

    def _active_category(self) -> str:
        if self.is_bound:
            ticked = _values(self.data, "categories")
            order = [k for k, _ in self.fields["categories"].choices]
            ticked.sort(key=lambda k: order.index(k) if k in order else len(order))
            primary = getattr(self.event, "kind", None)
            if primary in ticked:
                return primary
            return ticked[0] if ticked else ""
        initial = self.initial.get("categories") or self.fields["categories"].initial or []
        return initial[0] if initial else ""

    def people_view(self) -> dict:
        """What the template draws: one pick list per role (``person`` = ``role|person key``).
        ``needed``: the roles a category with needs asks for, the first category's first, with
        ``needs`` per category (the script shows the count of the first ticked category);
        ``more``: every other role someone holds, behind "Other roles"."""
        active = self._active_category()
        picked = self._posted_people() if self.is_bound else list(self.people_initial)
        chosen = {f"{role}|{key}" for role, key in picked if key}
        labels = dict(self.people_role_choices)
        needs: dict[str, dict[str, int]] = {}
        order = sorted(self.people_needs.items(), key=lambda kv: kv[0] != active)
        for category, category_needs in order:
            for need in category_needs:
                needs.setdefault(need["role"], {})[category] = need["count"]

        def role_view(role):
            choices = [(f"{role}|{p.key}", p.name) for p in self.people_offers.get(role, [])]
            return {
                "role": role,
                "label": labels.get(role) or people.role_label(role),
                "id": "people-" + (role.replace(".", "-") or "staff"),
                "needs": json.dumps(needs.get(role, {})),
                "need_now": needs.get(role, {}).get(active, 0),
                "choices": choices,
                "selected": sorted(chosen & {value for value, _name in choices}),
            }

        needed = [role_view(role) for role in needs]
        more = [
            role_view(role)
            for role, _label in self.people_role_choices
            if role not in needs and self.people_offers.get(role)
        ]
        return {
            "needed": needed,
            "more": more,
            "open_more": any(r["selected"] for r in more),
        }


class _EventFields(_PeopleRows, _EventFormBase):
    """The fields of one event, shared by the Add events screen and the edit screen (the same
    screen with one item)."""

    name = forms.CharField(label=_("Name"), max_length=120)
    # MV-1 / MV-2: an event may have several Event categories. The first one in the list decides
    # colour and defaults (``kind``); ``categories`` holds all of them.
    categories = forms.MultipleChoiceField(
        label=_("Calendar item category"),
        choices=(),
        widget=PickList(noun=pgettext_lazy("after a number", "categories selected"), rows=8),
        error_messages={"required": _("Tick at least one calendar item category.")},
        help_text=_(
            "Tick every category that fits. The first one in the list gives the color and "
            "the defaults."
        ),
    )
    scheduling = forms.ChoiceField(
        label=_("Scheduling"),
        choices=SCHEDULING_CHOICES,
        required=False,
        widget=PickList(single=True, label=_("Scheduling")),
        help_text=_(
            "Info only: nobody is busy, nothing warns. Try to avoid: matches are scheduled here "
            "only with a warning. Avoid: nothing is scheduled here."
        ),
    )
    tables = forms.ModelMultipleChoiceField(
        queryset=Field.objects.none(),
        required=False,
        label=_("Location"),
        widget=PickList(
            noun=pgettext_lazy("after a number", "locations selected"),
            noun_one=pgettext_lazy("after a number", "location selected"),
            group_by=locations.item_heading,
            first_group=locations.SHARED_HEADING,
            search_label=_("Find a location"),
            always_search=True,
        ),
        help_text=_(
            "Locations the calendar item holds: each is busy for its time. Calendar items "
            "rarely use more than one location."
        ),
    )
    audience = AudienceField()
    grid_after = forms.ChoiceField(
        choices=TeamEvent.GridAfter.choices,
        required=False,
        initial=TeamEvent.GridAfter.RESTART,
        label=_("After an Avoid"),
        widget=PickList(single=True, label=_("After an Avoid")),
        help_text=_("Avoid only: where the slot grid continues once it ends."),
    )
    custom_start = TournamentDateTimeField(required=False, label=_("Grid restarts at"))
    staff = forms.CharField(
        max_length=200,
        required=False,
        label=_("Staff note"),
        help_text=_("An extra label for staff only. Never shown to teams or the public."),
    )
    public = forms.BooleanField(
        required=False,
        label=_("Also show on the public calendar"),
        help_text=_(
            "And on the tournament page. The calendar item category gives the default; "
            "who it is told is set by publishing."
        ),
    )


class EditEventForm(TokenFormMixin, _EventFields):
    """The calendar item page in edit mode: the Add page with one item (P-C16'). Its Day and
    From-to are the page's own inputs (no form fields): they and a drag in the small calendar
    write ``items_json``, which carries the one item back. The reminders rows are the shared ones
    (``evrem__value`` / ``evrem__unit`` before the start, ``evrem_at`` fixed times)."""

    items_json = forms.CharField(required=False, widget=forms.HiddenInput)

    token_required = False

    def version_conflict(self, current):
        return str(Stale(current))

    def __init__(self, *args, tournament, leagues, can_global, event=None, **kwargs):
        self.instance = event
        super().__init__(*args, **kwargs)
        _accept_legacy_kind(self)
        self.can_global = can_global
        self.event = event
        self._setup_common(tournament, leagues)
        self.fields["custom_start"].tournament_timezone = self.tz
        self.fields["categories"].choices = _category_choices(
            tournament, keep=event.kind if event else None
        )
        self.fields["categories"].widget.attrs["data-scheduling-defaults"] = json.dumps(
            {c.key: c.default_scheduling for c in categories_of(tournament)}
        )
        self.item = None
        self.reminder_rows = None
        self._setup_people(event)

    def clean(self):
        # Keep the draft rows even if the event version check refuses the whole edit.
        if "reminders_present" in self.data:
            self._read_reminders()
        cleaned = super().clean()
        kind = _set_categories(self, cleaned)
        _check_scope_for(self, cleaned)
        self._clean_people()
        from core.team_events import plan as event_plan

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
                None, _("The calendar item is not scheduled: drag it on the calendar first.")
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
            self.add_error("grid_after", _("Choose where the grid continues after this block."))
        if cleaned.get("grid_after") != TeamEvent.GridAfter.CUSTOM:
            cleaned["custom_start"] = None
        elif not cleaned.get("custom_start"):
            self.add_error("custom_start", _("Enter the time the grid restarts."))
        elif ends and cleaned["custom_start"] < ends:
            self.add_error("custom_start", _("The grid cannot restart before the block ends."))
        return cleaned

    def _read_reminders(self):
        from core.notifications import reminders, reminders_describe

        try:
            befores = reminders.parse_rows(self.data, "evrem")
            at = reminders_describe.parse_at(
                [{"at": v} for v in self.data.getlist("evrem_at")], self.tz
            )
        except (reminders.ReminderError, reminders_describe.PanelError) as exc:
            self.add_error(None, str(exc))
        else:
            self.reminder_rows = (befores, at)

    def service_data(self) -> dict:
        data = {k: v for k, v in self.cleaned_data.items() if k not in ("items_json", "tables")}
        tables = list(self.cleaned_data.get("tables") or [])
        data["fields"] = tables
        data["starts_at"], data["ends_at"] = self.item["start"], self.item["end"]
        return self._with_people(data)


class AddEventsForm(_EventFields):
    """The Add calendar items page (P-C16): one form for one event, several instances or a slot
    per team. The "When" choice places the items (once: also the page's Day and From-to inputs),
    and they are dragged in the small calendar (``items_json`` carries them back)."""

    WHEN = [
        ("once", _("Once")),
        ("multiple", _("Multiple times")),
        ("per_team", _("One slot per team")),
    ]

    custom_start = None
    grid_after = forms.ChoiceField(
        choices=[
            ("restart", _("Restart the grid at the end of the Avoid calendar item")),
            ("keep", _("Keep the day's rhythm")),
        ],
        required=False,
        initial="restart",
        label=_("After an Avoid"),
        widget=PickList(single=True, label=_("After an Avoid")),
        help_text=_("Avoid only: where the slot grid continues once it ends."),
    )
    when = forms.ChoiceField(
        label=_("When"), choices=WHEN, initial="once", widget=forms.RadioSelect
    )
    length = forms.IntegerField(
        label=_("Length"), min_value=1, max_value=480, initial=60, help_text=_("Minutes.")
    )
    instances = forms.IntegerField(
        label=_("Instances"), min_value=1, max_value=60, initial=2, required=False
    )
    slot_teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        required=False,
        label=_("Teams"),
        widget=PickList(
            group_by=team_league_group, noun=_("teams picked"), noun_one=_("team picked"), rows=9
        ),
        help_text=_("Each team you pick gets its own slot."),
    )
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
        self.fields["slot_teams"].queryset = (
            Team.objects.filter(league__tournament=tournament)
            .select_related("league")
            .order_by("league__order", "league__abbrev", "name", "pk")
        )
        self.items = []
        self._setup_people()
        if not self.is_bound:  # the Scheduling select starts on the category's default
            self.initial.setdefault(
                "scheduling", default_scheduling(tournament, self._active_category())
            )

    def clean(self):
        cleaned = super().clean()
        _set_categories(self, cleaned)
        _check_scope_for(self, cleaned)
        self._clean_people()
        if cleaned.get("when") == "multiple" and not cleaned.get("instances"):
            self.add_error("instances", _("How many instances?"))
        if cleaned.get("when") == "per_team" and not cleaned.get("slot_teams"):
            self.add_error("slot_teams", _("Pick the teams that each get a slot."))
        raw = cleaned.get("items_json") or ""
        try:
            parsed = json.loads(raw) if raw else []
        except ValueError:
            parsed = []
        from core.team_events import plan as event_plan

        try:
            self.items = event_plan.items_from_json(self.tournament, parsed)
        except event_plan.PlanError as exc:
            self.add_error(None, str(exc))
        if not self.items and not self.errors:
            self.add_error(
                None,
                _(
                    "Nothing is scheduled yet: use Schedule the calendar items, then adjust them "
                    "on the calendar."
                ),
            )
        picked = cleaned.get("slot_teams")
        if cleaned.get("when") == "per_team" and picked and self.items:
            # One slot for each picked team, no other: what was planned must match the pick list.
            slotted = sorted(i["team"].pk if i["team"] else 0 for i in self.items)
            if slotted != sorted(t.pk for t in picked):
                self.add_error(
                    "slot_teams",
                    _(
                        "The slots do not match the teams picked: schedule the calendar items again."
                    ),
                )
        return cleaned

    def batch_data(self) -> dict:
        """The part of the batch every item shares, in the shape ``save_team_events`` wants."""
        c = self.cleaned_data
        data = {
            "name": c["name"],
            "kind": c["kind"],
            "categories": c["categories"],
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
        return self._with_people(data)
