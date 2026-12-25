"""The parts both person forms are built from, the volunteer application and the staff's person
form: when they can help (``core.people.availability``), one field per custom qualification,
"Your data" (the privacy notice and the two opt-in boxes, ``core.people.consent``) and the dietary
requirements."""

import zoneinfo

from django import forms

from core.calendar.hours import availability_days, day_label
from core.people.availability import day_picks, time_exists
from core.people.consent import (
    BOXES_HELP,
    OTHER_EVENTS_LABEL,
    RETAIN_LABEL,
    confirmed_current,
    current_notice,
    notice_token,
)
from core.people.models import Person
from core.people.qualifications import MAX_NUMBER, YES, Qualification
from core.web.widgets import PickList, PickOne

DAYS_FIELD = "available_days"


class AvailabilityFieldsMixin:
    """``available_days`` (a tick per tournament day) and, per day, optional ``from_<date>`` /
    ``to_<date>`` times: a ticked day with no times is the whole day. The page draws one row per
    day (``people/_availability_times.html``: tick, then Whole day / From-to, then the times only
    for From-to). Not a pick list: a pick list cannot hold a choice and times per row."""

    availability_days: list = []
    _picks_before: dict = {}

    def add_availability_fields(self, tournament, person=None) -> None:
        self.availability_tz = zoneinfo.ZoneInfo(tournament.timezone)
        self.availability_days = availability_days(tournament)
        picks = day_picks(person) if person is not None and person.pk else {}
        self._picks_before = picks
        if picks:
            self.initial.update(availability_initial(picks))
        self.fields[DAYS_FIELD] = forms.MultipleChoiceField(
            required=False,
            widget=forms.CheckboxSelectMultiple,
            label="Days you can help",
            choices=[(day.isoformat(), day_label(day)) for day in self.availability_days],
            help_text="Tick the days you can come.",
        )
        for day in self.availability_days:
            for part, label in (("from", "From"), ("to", "To")):
                self.fields[f"{part}_{day.isoformat()}"] = forms.TimeField(
                    required=False,
                    label=f"{label} on {day_label(day)}",
                    widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
                )

    @property
    def availability_names(self) -> set[str]:
        return {
            f"{part}_{day.isoformat()}" for day in self.availability_days for part in ("from", "to")
        }

    def availability_rows(self) -> list[dict]:
        """One row per tournament day: ``iso``, ``label``, its ``box`` (the day's tick) and its
        ``start`` and ``end`` time fields."""
        boxes = self[DAYS_FIELD].subwidgets
        return [
            {
                "iso": day.isoformat(),
                "label": day_label(day),
                "box": box,
                "start": self[f"from_{day.isoformat()}"],
                "end": self[f"to_{day.isoformat()}"],
            }
            for day, box in zip(self.availability_days, boxes, strict=True)
        ]

    def clean_availability(self, cleaned) -> None:
        """Times count only on a ticked day; a day has both times or none, from before to, each
        on the tournament's clock that day (not in the hour the clocks skip)."""
        ticked = set(cleaned.get(DAYS_FIELD) or [])
        for day in self.availability_days:
            iso = day.isoformat()
            names = (f"from_{iso}", f"to_{iso}")
            if iso not in ticked:
                for name in names:
                    self._errors.pop(name, None)
                    cleaned[name] = None
                continue
            start, end = (cleaned.get(name) for name in names)
            if any(name in self._errors for name in names) or (start is None and end is None):
                continue
            if start is None or end is None:
                self.add_error(names[start is not None], "Give both times, or leave both empty.")
            elif skipped := [
                name
                for name, time in zip(names, (start, end), strict=True)
                if not time_exists(day, time, self.availability_tz)
            ]:
                for name in skipped:
                    self.add_error(
                        name, "This time does not exist that day: the clocks go forward."
                    )
            elif end <= start:
                self.add_error(names[1], "The end must be after the start.")

    def availability_picks(self) -> dict:
        """``{day: None | (from, to)}`` of the ticked days, as cleaned."""
        ticked = set(self.cleaned_data.get(DAYS_FIELD) or [])
        return {
            day: (
                (
                    self.cleaned_data[f"from_{day.isoformat()}"],
                    self.cleaned_data[f"to_{day.isoformat()}"],
                )
                if self.cleaned_data.get(f"from_{day.isoformat()}")
                else None
            )
            for day in self.availability_days
            if day.isoformat() in ticked
        }

    def availability_changed_days(self) -> set:
        """The days whose pick differs from what the person had when the form was made: a person
        form saves only these, so a day with several windows survives an untouched save."""
        after = self.availability_picks()
        return {
            day
            for day in self.availability_days
            if after.get(day, "off") != self._picks_before.get(day, "off")
        }


def availability_initial(picks) -> dict:
    """The days and times of :func:`day_picks` as a form starts from them."""
    initial = {DAYS_FIELD: [day.isoformat() for day in picks]}
    for day, times in picks.items():
        if times:
            initial[f"from_{day.isoformat()}"], initial[f"to_{day.isoformat()}"] = times
    return initial


def value_field(qualification: Qualification) -> forms.Field:
    """The form field for a person's value of ``qualification``; empty means not given.

    ``core.forms.role_requirements.RequirementForm`` builds a role's minimum from the same kinds,
    but the stored text differs: a person's yes is stored as ``"yes"`` (see :func:`_stored`), a
    yes/no requirement as ``""``. A change to one kind's field belongs in both."""
    name = qualification.name
    if qualification.kind == Qualification.Kind.YES_NO:
        return forms.BooleanField(required=False, label=name)
    if qualification.kind == Qualification.Kind.NUMBER:
        return forms.IntegerField(
            required=False,
            min_value=0,
            max_value=MAX_NUMBER,
            label=name,
            widget=forms.NumberInput(attrs={"data-field-short": ""}),
        )
    return forms.ChoiceField(
        required=False,
        label=name,
        choices=[("", "Not given"), *((level, level) for level in qualification.levels)],
        widget=PickOne(name),
    )


def _initial(qualification: Qualification, value: str):
    if qualification.kind == Qualification.Kind.YES_NO:
        return value == YES
    if qualification.kind == Qualification.Kind.NUMBER:
        return int(value) if value.isdecimal() else None
    return value if value in qualification.levels else ""


def _stored(qualification: Qualification, value) -> str:
    if qualification.kind == Qualification.Kind.YES_NO:
        return YES if value else ""
    return "" if value in (None, "") else str(value)


def initial_values(person) -> dict:
    """``person``'s stored custom values as the fields' initial values."""
    rows = person.qualification_values.select_related("qualification")
    return {
        f"qualification_{row.qualification_id}": _initial(row.qualification, row.value)
        for row in rows
    }


class QualificationFieldsMixin:
    """Adds ``qualification_<pk>`` per custom qualification of the tournament, filled from
    ``person``'s values unless the form's ``initial`` names it. Age and English, the built-ins,
    are the person's own fields, which the forms have already."""

    #: Set by :meth:`add_qualification_fields`; a form that never called it fails on first use.
    qualification_names: list[str]

    def add_qualification_fields(self, tournament, person=None, *, changes_only=False) -> None:
        """Applications post the values shown when the page opened alongside the edits."""
        self.custom_qualifications = list(tournament.qualifications.filter(person_field=""))
        stored = initial_values(person) if person is not None and person.pk else {}
        self.qualification_names = []
        for qualification in self.custom_qualifications:
            name = f"qualification_{qualification.pk}"
            self.fields[name] = value_field(qualification)
            self.fields[name].show_hidden_initial = changes_only
            if name not in self.initial and name in stored:
                self.initial[name] = stored[name]
            self.qualification_names.append(name)

    @property
    def qualification_fields(self) -> list:
        """The bound fields, for the template."""
        return [self[name] for name in self.qualification_names]

    def qualification_values(self) -> dict:
        """``{Qualification: text}`` to store (``core.people.qualification_service.save_values``),
        ``""`` where cleared. On an application, only a box that was ticked on the page
        and submitted unticked clears a yes/no granted by an organizer."""
        return {
            qualification: _stored(qualification, self.cleaned_data[name])
            for qualification, name in zip(
                self.custom_qualifications, self.qualification_names, strict=True
            )
            if not self.fields[name].show_hidden_initial or name in self.changed_data
        }


#: The tick under the notice. It is asked when the application is sent, so a draft never keeps it.
NOTICE_FIELD = "privacy_notice"
#: Posted beside the tick: the token of the words the page showed (``notice_token``).
NOTICE_SHOWN = "shown_notice"
BOX_FIELDS = ("retain_data", "other_events")


def _box(label: str) -> forms.BooleanField:
    return forms.BooleanField(
        required=False,
        label=label,
    )


class ConsentFieldsMixin:
    """Adds the notice tick and the two boxes to a form.

    ``notice`` is the text the tournament shows now (None: it has none, and nothing is
    confirmed). The tick is left out once the person confirmed that text
    (``notice_confirmed_at`` says when). Otherwise it is shown, and sending an application
    (``tick_required``) needs it from everyone, whether they are new here or already have a
    record (by account, by e-mail, or added by an organizer). The person is told when the text
    changed since they confirmed it (``notice_earlier_at``).
    """

    notice = None
    notice_confirmed_at = None
    notice_earlier_at = None
    boxes_help = BOXES_HELP

    def add_consent_fields(self, tournament, person=None, *, tick_required: bool = True) -> None:
        self.notice = current_notice(tournament)
        if person is not None and confirmed_current(person, self.notice):
            self.notice_confirmed_at = person.privacy_notice_at
        elif self.notice is not None:
            if person is not None:
                self.notice_earlier_at = person.privacy_notice_at
            self.fields[NOTICE_FIELD] = forms.BooleanField(
                required=tick_required,
                label="I have read this privacy notice",
                error_messages={"required": "Confirm that you have read the privacy notice."},
            )
        self.fields["retain_data"] = _box(RETAIN_LABEL)
        self.fields["other_events"] = _box(OTHER_EVENTS_LABEL)
        if person is not None:
            # Their stored answers, so sending the form again withdraws nothing by accident.
            self.initial.setdefault("retain_data", person.retain_data_at is not None)
            self.initial.setdefault("other_events", person.other_events_at is not None)

    @property
    def notice_token(self) -> str:
        return notice_token(self.notice)

    def clean_privacy_notice(self) -> bool:
        """A tick confirms the words the page showed. Sent without their token, or from a page
        that showed other words (the notice was changed while it was open), it confirms
        nothing: the form comes back with the text it shows now."""
        ticked = self.cleaned_data[NOTICE_FIELD]
        if ticked and self.data.get(self.add_prefix(NOTICE_SHOWN)) != self.notice_token:
            raise forms.ValidationError(
                "The privacy notice changed while you had this page open. Read it again and "
                "confirm it."
            )
        return ticked

    def consent_answers(self) -> dict:
        """What was answered, as :func:`core.people.consent.record_answers` takes it."""
        data = self.cleaned_data
        return {
            "notice": self.notice if data.get(NOTICE_FIELD) else None,
            "retain": data["retain_data"],
            "other_events": data["other_events"],
        }


class ConsentForm(ConsentFieldsMixin, forms.Form):
    """The volunteer's own "Your data" page: the same fields for the person they already are."""

    def __init__(self, *args, tournament, person, **kwargs):
        super().__init__(*args, **kwargs)
        # Only sending an application needs the tick; here ticking it is how they confirm.
        self.add_consent_fields(tournament, person, tick_required=False)

    def withdraw_only(self) -> bool:
        """Make the form one that can only withdraw (an archived tournament is read-only): the
        tick goes, and a box that is not ticked cannot be. Returns whether the post asked for
        one of those."""
        tick = self.fields.pop(NOTICE_FIELD, None)
        asked = tick is not None and bool(self.data.get(self.add_prefix(NOTICE_FIELD)))
        for name in BOX_FIELDS:
            if not self.initial[name]:
                self.fields[name].disabled = True
                asked = asked or bool(self.data.get(self.add_prefix(name)))
        return asked


#: Shown while the tournament asks for them (``Tournament.asks_dietary``). Only the organizers and
#: those who manage the volunteers see them; the caterer page counts them without names.
DIETARY_FIELDS = ("dietary", "dietary_note")


def dietary_section_present(form) -> bool:
    """An empty multi-select posts nothing, but even a blank note posts its name.
    Neither key is present on a page opened before the tournament enabled the questions.
    """
    return not form.is_bound or any(form.add_prefix(name) in form.data for name in DIETARY_FIELDS)


def dietary_fields(*, own: bool) -> dict:
    """The two fields, worded for the volunteer (``own``) or for the staff editing them."""
    return {
        "dietary": forms.MultipleChoiceField(
            required=False,
            choices=Person.Diet.choices,
            label="Dietary requirements",
            widget=PickList(noun="selected", rows=8),
            help_text=(
                "Pick every one that applies, so the catering can plan. Only the organizers and "
                "those who manage the volunteers see it; the caterer gets counts without names."
                if own
                else "Only the organizers and those who manage the volunteers see these."
            ),
        ),
        "dietary_note": Person._meta.get_field("dietary_note").formfield(
            help_text="Anything else the kitchen should know." if own else "",
        ),
    }
