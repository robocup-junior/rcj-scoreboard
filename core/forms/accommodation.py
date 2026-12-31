"""Accommodation (Shape 4) forms: the tournament's beds and blocks, a volunteer's request with
the proof of travel, and a confirmer's decision. The rules are in ``core.people.accommodation``."""

import datetime

from django import forms
from django.forms import BaseModelFormSet, modelformset_factory
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm, posted_token_matches, snapshot_token
from core.forms.translations import TranslationsMixin
from core.models import AccommodationBlock, AccommodationRequest, Role, Tournament
from core.models.hours import tournament_tz
from core.people.accommodation import (
    MAX_FILE_BYTES,
    MAX_FILE_MB,
    MAX_FILES,
    block_tree,
    day_words,
    night_label,
    nights_with,
    offered_days,
    suggested_days,
)
from core.web.widgets import PickList


def _style(form):
    for field in form.fields.values():
        widget = field.widget
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs["class"] = "form-check-input"
        elif isinstance(widget, (forms.CheckboxSelectMultiple, forms.RadioSelect, forms.FileInput)):
            continue
        else:
            widget.attrs.setdefault("class", "form-control")


# --- the Blocks tab ---------------------------------------------------------------------------


class NightBedsMixin:
    """ "Nights differ" and a box for each offered night (``night_<date>``) with the beds of that
    night, and for each night saved before the days changed. An empty box keeps the usual number;
    unticked, no night keeps a number of its own."""

    def add_night_beds(self, tournament, saved: dict, usual) -> None:
        self.nights = nights_with(tournament, saved)
        self.fields["nights_differ"] = forms.BooleanField(
            required=False, label="Nights differ", initial=bool(saved)
        )
        # The renderer sets the class (core.web.forms_rendering); the CSS finds the box by this.
        self.fields["nights_differ"].widget.attrs["data-nights-differ"] = True
        for night in self.nights:
            field = forms.IntegerField(
                required=False, min_value=0, label=night.short, initial=saved.get(night.key)
            )
            field.widget.attrs.update(
                {
                    "placeholder": "" if usual is None else usual,
                    "aria-label": f"Beds {night.label}",
                    "data-night": night.key,
                }
            )
            self.fields[f"night_{night.key}"] = field

    @property
    def night_fields(self) -> list:
        return [self[f"night_{night.key}"] for night in self.nights]

    def night_beds(self) -> dict[str, int]:
        """The nights with a number of their own, as saved."""
        data = self.cleaned_data
        if not data.get("nights_differ"):
            return {}
        return {
            night.key: data[f"night_{night.key}"]
            for night in self.nights
            if data.get(f"night_{night.key}") is not None
        }


class AccommodationSettingsForm(NightBedsMixin, ModelForm):
    """The switch and the total beds per night, with the nights that differ."""

    token_extra_fields = ("accommodation_night_beds",)

    class Meta:
        model = Tournament
        fields = ("accommodation_enabled", "accommodation_total_beds")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.fields["accommodation_total_beds"].widget.attrs["class"] = (
            "form-control form-control-sm"
        )
        self.add_night_beds(
            self.instance,
            self.instance.accommodation_night_beds,
            self.instance.accommodation_total_beds,
        )

    def save(self, commit=True):
        tournament = self.instance
        tournament.accommodation_night_beds = self.night_beds()
        tournament.save(update_fields=[*self.Meta.fields, "accommodation_night_beds"])
        return tournament


class BlockForm(TranslationsMixin, NightBedsMixin, ModelForm):
    """One block: its name, its beds per night (and the nights that differ), the block it is
    inside, whether it is the default, and the roles whose volunteers sleep in it."""

    roles = forms.ModelMultipleChoiceField(
        queryset=Role.objects.none(),
        required=False,
        label="Roles that use it",
        widget=PickList(popover="Roles", empty="none", noun="roles selected", submit=False),
    )

    class Meta:
        model = AccommodationBlock
        fields = ("name", "beds", "parent", "is_default", "address", "details")
        widgets = {
            "parent": PickList(single=True, label="Inside", empty="Top level"),
            "address": forms.Textarea(attrs={"rows": 3}),
            "details": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament, roles, blocks, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["roles"].queryset = roles
        if self.instance.pk:
            self.initial["roles"] = [
                pk
                for pk, block_id in roles.values_list("pk", "accommodation_block")
                if block_id == self.instance.pk
            ]
        parent = self.fields["parent"]
        parent.label = "Inside"
        parent.queryset = blocks.exclude(pk=self.instance.pk) if self.instance.pk else blocks
        parent.empty_label = "Top level"
        self.fields["name"].widget.attrs.update(
            {"class": "form-control form-control-sm", "placeholder": "New block"}
        )
        self.fields["beds"].widget.attrs.update(
            {"class": "form-control form-control-sm", "style": "max-width: 6rem"}
        )
        self.fields["is_default"].widget.attrs.update(
            {"class": "form-check-input", "aria-label": "Default"}
        )
        self.add_night_beds(tournament, self.instance.night_beds, self.instance.beds)
        if self.instance.pk:  # a new block is translated once it has its name
            self.add_translations(tournament)

    token_extra_fields = ("night_beds", "translations")

    def token_values(self, obj):
        # The roles are saved on the Role rows, so the block's own fields do not show them.
        values = super().token_values(obj)
        values["roles"] = sorted(obj.roles.values_list("pk", flat=True))
        return values

    def clean(self):
        data = super().clean()
        self.instance.night_beds = self.night_beds()
        return data

    def beds_on(self, key) -> int | None:
        """Its beds on the night ``key`` (None: the usual number)."""
        beds = self.cleaned_data.get("beds")
        return beds if key is None else self.night_beds().get(key, beds)


class BaseBlockFormSet(BaseModelFormSet):
    """The blocks of a tournament, with an empty row to add one. Blocks nest (``parent``): a
    top-level block needs its beds, a block inside another has at most the beds around it and
    none of its own when empty. A role sleeps in one block, no two blocks share a name, and
    exactly one block is the default (a single block is it by itself)."""

    def kept_forms(self) -> list:
        """The forms of the blocks that stay: saved ones not deleted, and a filled new row."""
        return [
            form
            for form in self.forms
            if (form.instance.pk or form.has_changed())
            and not (self.can_delete and self._should_delete_form(form))
        ]

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        kept = self.kept_forms()
        names: set[str] = set()
        picked: dict[int, str] = {}
        for form in kept:
            name = form.cleaned_data.get("name", "")
            if name.casefold() in names:
                form.add_error("name", f"There is already a block named {name}.")
            names.add(name.casefold())
            for role in form.cleaned_data.get("roles", ()):
                if role.pk in picked:
                    form.add_error(
                        "roles", f"{role.label} is in the block {picked[role.pk]} already."
                    )
                picked[role.pk] = name
        self._clean_tree(kept)
        defaults = [form for form in kept if form.cleaned_data.get("is_default")]
        if len(kept) == 1 and not defaults:
            kept[0].instance.is_default = True
        elif kept and len(defaults) != 1:
            raise forms.ValidationError("Tick Default on exactly one block.")

    def _clean_tree(self, kept):
        by_pk = {form.instance.pk: form for form in kept if form.instance.pk}
        deleted = {
            form.instance.pk: form.instance for form in self.deleted_forms if form.instance.pk
        }

        def parent_of(pk):
            parent = by_pk[pk].cleaned_data.get("parent")
            return parent.pk if parent else None

        for form in kept:
            data = form.cleaned_data
            parent = data.get("parent")
            if parent is None:
                if data.get("beds") is None:
                    form.add_error("beds", "A top-level block needs its beds.")
                continue
            if parent.pk in deleted:
                form.add_error(
                    "parent", f"{parent.name} is deleted: delete this block too, or move it out."
                )
                continue
            seen, pk = {form.instance.pk}, parent.pk
            while pk is not None and pk in by_pk and pk not in seen:
                seen.add(pk)
                pk = parent_of(pk)
            if pk is not None and pk in seen:
                form.add_error("parent", "A block cannot be inside itself.")
                continue
            # The nearest block around it with beds of its own caps it, night by night. A night
            # is checked only where a number of its own makes it differ from the usual check.
            usual = None
            for key in [None, *(night.key for night in form.nights)]:
                beds = form.beds_on(key)
                pk = parent.pk
                while pk in by_pk and by_pk[pk].beds_on(key) is None:
                    pk = parent_of(pk)
                cap = by_pk.get(pk)
                check = (beds, pk, cap.beds_on(key) if cap else None)
                if key is None:
                    usual = check
                elif check == usual:
                    continue
                if cap is not None and beds is not None and beds > cap.beds_on(key):
                    own = key is not None and key in form.night_beds()
                    form.add_error(
                        f"night_{key}" if own else "beds",
                        f"At most {cap.beds_on(key)}"
                        f"{'' if key is None else f' on {night_label(key)}'}"
                        f": the beds of {cap.cleaned_data['name']}.",
                    )

    def save_blocks(self, tournament) -> None:
        """Save the blocks of ``tournament`` and point each role at the block that picked it
        (none: the default block). A deleted block's confirmed beds move to the block around
        it, else to the default block; the volunteers picked for it, to the block around it,
        else to their role's block."""
        kept = self.kept_forms()
        for form in kept:
            block = form.instance
            if (
                block.pk is None
                or form.has_changed()
                or block.is_default != form.initial.get("is_default", block.is_default)
            ):
                block.tournament = tournament
                if block.pk is not None:
                    block.translations = form.merged_translations()
                block.save()
        default = next((form.instance for form in kept if form.instance.is_default), None)
        deleted = [form.instance for form in self.deleted_forms if form.instance.pk]
        gone = {block.pk for block in deleted}
        parents = dict(
            AccommodationBlock.objects.filter(tournament=tournament).values_list("pk", "parent_id")
        )

        def depth(pk):
            return 0 if parents.get(pk) is None else 1 + depth(parents[pk])

        for block in sorted(deleted, key=lambda block: -depth(block.pk)):
            target = block.parent_id
            while target in gone:
                target = parents.get(target)
            for request in AccommodationRequest.objects.filter(block=block):
                request.block_id = target if target is not None else getattr(default, "pk", None)
                request.save(update_fields=["block", "updated_at"])
            for person in block.people.all():
                person.accommodation_block_id = target
                person.save(update_fields=["accommodation_block"])
            block.delete()
        wanted: dict[int, int] = {}
        for form in kept:
            for role in form.cleaned_data.get("roles", ()):
                wanted[role.pk] = form.instance.pk
        for role in Role.objects.filter(tournament=tournament):
            block_id = wanted.get(role.pk)
            if role.accommodation_block_id != block_id:
                role.accommodation_block_id = block_id
                role.save(update_fields=["accommodation_block"])


BlockFormSet = modelformset_factory(
    AccommodationBlock,
    form=BlockForm,
    formset=BaseBlockFormSet,
    extra=1,
    can_delete=True,
)


def block_formset(tournament, data=None, *, inside=None):
    """The Blocks tab's formset for ``tournament``; ``inside`` (a block pk) puts the new row in
    that block. Its ``rows`` are the forms depth first, each with its ``depth`` and, for a block
    with blocks inside, ``inner`` (their beds together)."""
    blocks = AccommodationBlock.objects.filter(tournament=tournament)
    tree = block_tree(tournament)
    if inside is not None and inside not in {block.pk for block in tree}:
        inside = None
    formset = BlockFormSet(
        data,
        queryset=blocks,
        prefix="blocks",
        initial=[{"parent": inside}] if inside else None,
        form_kwargs={
            "tournament": tournament,
            "roles": Role.objects.filter(tournament=tournament).select_related("league"),
            "blocks": blocks,
        },
    )
    rank = {block.pk: index for index, block in enumerate(tree)}
    depth = {block.pk: block.depth for block in tree}
    inner: dict[int, int] = {}
    for block in tree:
        if block.parent_id is not None and block.beds is not None:
            inner[block.parent_id] = inner.get(block.parent_id, 0) + block.beds
    for form in formset.initial_forms:
        pk = form.instance.pk
        form.depth, form.inner = depth.get(pk, 0), inner.get(pk)
    for form in formset.extra_forms:
        form.depth, form.inner = (depth[inside] + 1 if inside else 0), None
    formset.rows = [
        *sorted(formset.initial_forms, key=lambda form: rank.get(form.instance.pk, len(rank))),
        *formset.extra_forms,
    ]
    return formset


# --- the nights picker ------------------------------------------------------------------------


def night_days(field, marks=None) -> list[dict]:
    """The days of the nights picker (``people/_nights_picker.html``) for the bound ``nights``
    field: each offered night's first day with its checkbox (``choice``) and its ``mark``
    (``marks`` by night key), then the morning after it, unless the next night starts that day. A
    night saved before the days changed can stand apart from the offered ones."""
    marks = marks or {}
    days, morning = [], None
    for choice in field:
        key = choice.data["value"]
        date = datetime.date.fromisoformat(key)
        if morning not in (None, date):
            days.append({"date": morning, "choice": None})
        days.append({"date": date, "choice": choice, "mark": marks.get(key, "")})
        morning = date + datetime.timedelta(days=1)
    if morning is not None:
        days.append({"date": morning, "choice": None})
    return days


# --- the volunteer's request ------------------------------------------------------------------


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Several files in one input; cleans to a list."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(item, initial) for item in data if item]
        return [single(data, initial)] if data else []


class VolunteerAccommodationForm(forms.Form):
    """The accommodation form of an accepted volunteer: whether they still need a bed, then how
    and when they travel with a proof of it, the room, special requests and their consent.
    With either of the last two answers the rest is not asked."""

    Answer, Travel, Room = (
        AccommodationRequest.Answer,
        AccommodationRequest.Travel,
        AccommodationRequest.Room,
    )

    bed_token = forms.CharField(required=False, widget=forms.HiddenInput)
    answer = forms.ChoiceField(
        label=_("Do you still need accommodation?"),
        choices=Answer.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    travel_mode = forms.ChoiceField(
        required=False,
        label=_("How do you travel to the tournament?"),
        choices=Travel.choices,
        widget=PickList(single=True, start_empty=True, empty=_("Choose one")),
    )
    arrives_on = forms.DateField(
        required=False, label=_("Day you arrive"), widget=forms.DateInput(attrs={"type": "date"})
    )
    leaves_on = forms.DateField(
        required=False, label=_("Day you leave"), widget=forms.DateInput(attrs={"type": "date"})
    )
    files = MultipleFileField(required=False, label=_("Upload your proof of travel"))
    proof_link = forms.URLField(
        required=False, max_length=500, label=_("Or a link to your ticket or booking")
    )
    proof_note = forms.CharField(
        required=False,
        max_length=200,
        label=_("Your travel times by car"),
        help_text=_("When you leave, from where, and when you arrive."),
    )
    remove = forms.MultipleChoiceField(
        required=False,
        widget=forms.CheckboxSelectMultiple,
        error_messages={
            "invalid_choice": _("The list of files has changed. Check the files and try again.")
        },
    )
    room = forms.ChoiceField(
        required=False,
        label=_("Which room suits you?"),
        choices=Room.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        help_text=_("Rooms are shared with other volunteers."),
    )
    note = forms.CharField(
        required=False,
        max_length=1000,
        label=_("Special requests (optional)"),
        help_text=_("For example someone you would like to share with, or an accessible room."),
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    consent = forms.BooleanField(
        required=False,
        label=_(
            "The organizers may share my name, dates and room preference with the accommodation "
            "provider."
        ),
    )

    def __init__(self, *args, tournament, request, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.days = offered_days(tournament)
        self.stored = list(request.files.all())
        self.fields["remove"].choices = [(str(f.pk), f.original_name) for f in self.stored]
        self.fields["files"].widget.attrs["accept"] = "application/pdf,image/*"
        self.fields["files"].help_text = _(
            "A PDF or a photo of your ticket or booking. Up to %(files)s files, %(size)s MB each."
        ) % {"files": MAX_FILES, "size": MAX_FILE_MB}
        _style(self)
        if self.days:
            for name in ("arrives_on", "leaves_on"):
                self.fields[name].widget.attrs.update(
                    min=self.days[0].isoformat(), max=self.days[1].isoformat()
                )

    @classmethod
    def starting(cls, tournament, person, request):
        """The form as it opens: what was answered, else the travel plans of the application."""
        arrives, leaves = suggested_days(person)
        return cls(
            tournament=tournament,
            request=request,
            initial={
                "bed_token": cls.token_of(person, request),
                "answer": request.answer,
                "travel_mode": request.travel_mode,
                "arrives_on": request.arrives_on or arrives,
                "leaves_on": request.leaves_on or leaves,
                "proof_link": request.proof_link,
                "proof_note": request.proof_note,
                "room": request.room,
                "note": request.note,
                "consent": request.consented_at is not None,
            },
        )

    @staticmethod
    def token_of(person, request) -> str:
        """What this form can change, as stored."""
        return snapshot_token(
            person,
            {
                "state": request.state,
                "answered": request.answered_at,
                "files": sorted(request.files.values_list("pk", flat=True)),
            },
        )

    def check_bed(self, person) -> bool:
        """Under the tournament lock, before replacing the answers."""
        self.stale = not posted_token_matches(
            self.token_of(person, self.request), self.data, "bed_token"
        )
        if self.stale:
            self.add_error(None, _("This form changed since you opened it."))
        return not self.stale

    def clean_remove(self):
        # A repeated checkbox value still deletes just one of this request's files.
        return {int(pk) for pk in self.cleaned_data["remove"]}

    def clean_files(self):
        uploads = self.cleaned_data["files"]
        for upload in uploads:
            if upload.size > MAX_FILE_BYTES:
                raise forms.ValidationError(
                    _("%(file)s: File is too large (max %(size)s MB).")
                    % {"file": upload.name, "size": MAX_FILE_MB}
                )
        return uploads

    def clean(self):
        data = super().clean()
        if data.get("answer") != self.Answer.NEEDED:
            # The rest is not asked, so nothing typed there counts.
            for name in [name for name in self._errors if name not in ("answer", "__all__")]:
                del self._errors[name]
            return data
        for name, missing in (
            ("travel_mode", _("Choose how you travel.")),
            ("arrives_on", _("Give the day you arrive.")),
            ("leaves_on", _("Give the day you leave.")),
            ("room", _("Choose a room preference.")),
            ("consent", _("We need this to book a bed for you.")),
        ):
            if not data.get(name) and name not in self._errors:
                self.add_error(name, missing)
        self._clean_days(data)
        self._drop_other_travel(data)
        kept = len(self.stored) - len(data.get("remove", ()))
        files = kept + len(data.get("files", ()))
        if files > MAX_FILES:
            self.add_error(
                "files", _("At most %(files)s files. Delete one first.") % {"files": MAX_FILES}
            )
        ticketed = data.get("travel_mode") in AccommodationRequest.TICKETED
        if ticketed and not files and not data.get("proof_link") and "files" not in self._errors:
            self.add_error(
                "files", _("Upload your ticket or give a link: we need it for a flight or a train.")
            )
        # The volunteer procedures ask for car plans in words, as there is no ticket.
        if data.get("travel_mode") == AccommodationRequest.Travel.CAR and not data.get(
            "proof_note"
        ):
            self.add_error("proof_note", _("Describe your travel plans: we need them for a car."))
        return data

    def _drop_other_travel(self, data) -> None:
        """Only a flight or a train has a proof, and only a car has travel times: what belongs to
        another way of travelling is not shown, so it does not count and goes."""
        mode = data.get("travel_mode")
        if not mode:
            return
        unasked = []
        if mode not in AccommodationRequest.TICKETED:
            unasked += ["files", "proof_link"]
            data["remove"] = {stored.pk for stored in self.stored}
        if mode != AccommodationRequest.Travel.CAR:
            unasked.append("proof_note")
        for name in unasked:
            self._errors.pop(name, None)
            data[name] = [] if name == "files" else ""

    def _clean_days(self, data) -> None:
        arrives, leaves = data.get("arrives_on"), data.get("leaves_on")
        if not (arrives and leaves):
            return
        if leaves <= arrives:
            self.add_error("leaves_on", _("The day you leave is after the day you arrive."))
        elif self.days and (arrives < self.days[0] or leaves > self.days[1]):
            self.add_error(
                "arrives_on" if arrives < self.days[0] else "leaves_on",
                _("Accommodation is offered from %(first)s to %(last)s.")
                % {"first": day_words(self.days[0]), "last": day_words(self.days[1])},
            )


# --- the confirmer's decision -----------------------------------------------------------------


class ConfirmForm(forms.Form):
    """A confirmer's decision on one request: as asked, with other nights or another block, or
    sent back to the volunteer with a note."""

    APPROVE, CHANGE, REWORK = "approve", "change", "rework"

    decision = forms.ChoiceField(
        label="Decision",
        choices=[
            (APPROVE, "Confirm as asked: the current nights and block"),
            (CHANGE, "Confirm with changes: edit the nights or the block"),
            (REWORK, "Send the form back to the volunteer with a note"),
        ],
        initial=APPROVE,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    nights = forms.MultipleChoiceField(
        required=False,
        label="Nights",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    block = forms.ChoiceField(
        required=False,
        label="Block",
        widget=PickList(single=True, label="Block"),
    )
    note = forms.CharField(
        required=False,
        max_length=1000,
        label="Note to the volunteer (optional)",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    #: Asked for "Send the form back" while the day to answer by is over (``past_day``).
    due_on = forms.DateField(
        required=False,
        label="New day to answer by",
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control w-auto"}),
    )
    #: The beds over an organizer said yes to (``core.people.accommodation.NeedsConfirm``).
    override = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, tournament, blocks, asked=(), past_day=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = timezone.localdate(timezone=tournament_tz(tournament))
        if not past_day:
            del self.fields["due_on"]
        self.fields["nights"].choices = [(n.key, n.label) for n in nights_with(tournament, asked)]
        self.fields["block"].choices = [(str(b.pk), b.name) for b in blocks]

    def clean(self):
        data = super().clean()
        decision = data.get("decision")
        if decision == self.CHANGE and not data.get("nights"):
            self.add_error("nights", "Tick at least one night.")
        if decision == self.CHANGE and self.fields["block"].choices and not data.get("block"):
            self.add_error("block", "Choose a block.")
        if decision == self.REWORK and not data.get("note"):
            self.add_error("note", "Tell the volunteer what to change.")
        late = "due_on" in data and (data["due_on"] is None or data["due_on"] < self.today)
        if decision == self.REWORK and late:
            self.add_error("due_on", "Choose the day to answer by, from today on.")
        return data

    @property
    def block_id(self) -> int | None:
        value = self.cleaned_data.get("block")
        return int(value) if value else None
