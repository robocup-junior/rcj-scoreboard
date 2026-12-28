"""The volunteer form: one form for applying on the tournament page and through a join link."""

from django import forms
from django.db.models import Case, F, IntegerField, When
from django.utils.formats import date_format
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm, TokenFormMixin, posted_token_matches, snapshot_token
from core.forms.accommodation import night_days
from core.forms.availability import DAYS_FIELD, AvailabilityFieldsMixin
from core.forms.consent import BOX_FIELDS, NOTICE_FIELD, ConsentFieldsMixin
from core.forms.dietary import (
    clean_dietary,
    dietary_fields,
    dietary_section_present,
    fill_dietary_text,
)
from core.forms.qualification_fields import QualificationFieldsMixin, initial_values
from core.forms.referee_card import CARD_FIELDS, RefereeCardMixin
from core.forms.spoken import SpokenLanguagesField
from core.forms.translations import TranslationsMixin
from core.forms.travel import TRAVEL_TIMES, TravelTimesMixin
from core.i18n import content
from core.models import Tournament
from core.people.accommodation import nights_with, request_of
from core.people.applications import DETAILS, UNDECIDED, applicant_person
from core.people.models import EnglishLevel, Person, Role
from core.people.names import shown_role, shown_role_label, shown_role_name
from core.people.registration import offered as registration_offered
from core.people.service import REFEREE_ROLE
from core.roles import ROLES, SPORTS_ORDERED, Sport
from core.web.widgets import PickList, RankedChoiceField, RankedPicker
from documents.review_offers import (
    MIN_TOTAL,
    TOO_FEW,
    ReviewCountsMixin,
    offer_counts,
    reviewable_documents,
    role_league_ids,
)


def wish_choices(tournament):
    """The roles someone can wish for: the tournament's roles except the committee seats."""
    committees = [key for key, role in ROLES.items() if role.committee]
    return (
        # Through the tournament, so each role has it at hand for its translations.
        tournament.roles.exclude(permission__in=committees).select_related("league")
    )


def wish_label(role) -> str:
    """A role as the wish picker names it: "Sport: Name" for a role of a sport without a league
    ("Soccer: Referee", "Rescue: Judge"), one pattern for all; a league role keeps its league's
    short name ("IR Judge") and a role of no sport its own name. A translated built-in name says
    its sport already."""
    sport = Sport(role.sport).label if role.sport else ""
    if role.league_id or not sport:
        return shown_role_label(role)
    name = shown_role(role)
    if name == shown_role_name(role.name) != role.name:
        return name
    if name.casefold().startswith(sport.casefold()):
        name = name[len(sport) :].lstrip(": ").strip() or name
    return f"{sport}: {name[:1].upper()}{name[1:]}"


#: The questions of an international tournament (Shape 7), in the card "RoboCup registration".
REGISTRATION_FIELDS = ("registration_support", "symposium_attending", "visa_letter")
#: What the card of the days asks besides them.
TRAVEL_FIELDS = ("availability_note", "travelling_with_team", "team_name", "staying_with_team")
#: The bed request sent with the application (``core.people.accommodation.save_request``).
BED_FIELDS = ("wants_bed", "nights", "bed_note")


def yes_no(value):
    return {"yes": True, "no": False}[value]


def registration_fields() -> dict:
    """The volunteer's questions about their RoboCup registration in Cvent, the symposium and
    the visa letter."""
    box = {"widget": forms.CheckboxInput(attrs={"class": "form-check-input"})}
    return {
        "registration_support": Person._meta.get_field("registration_support").formfield(
            label=_("I need help with RoboCup registration"),
            help_text=_("Free registration may be available for accepted volunteers."),
            **box,
        ),
        "symposium_attending": Person._meta.get_field("symposium_attending").formfield(
            label=_("Will you attend the RoboCup Symposium?"), help_text="", **box
        ),
        "visa_letter": Person._meta.get_field("visa_letter").formfield(
            label=_("I need a visa invitation letter"), help_text="", **box
        ),
    }


#: The English levels in the volunteer's words; staff read the short names (``EnglishLevel``).
ENGLISH_LEVELS = (
    (EnglishLevel.NONE, _("Not at all")),
    (EnglishLevel.BASIC, _("I understand but I am not comfortable speaking")),
    (EnglishLevel.INTERMEDIATE, _("I can hold a basic conversation")),
    (EnglishLevel.FLUENT, _("I speak English very well")),
    (EnglishLevel.NATIVE, _("I am a native speaker")),
)


def _sport_rank():
    """Order roles by sport (general first, then Rescue, OnStage, Soccer), league, name."""
    return Case(
        *(When(sport=sport.value, then=n) for n, sport in enumerate(SPORTS_ORDERED, start=1)),
        default=0,
        output_field=IntegerField(),
    )


class JoinSettingsForm(ModelForm):
    """The three join switches live on separate cards, each saved independently."""

    class Meta:
        model = Tournament
        fields = (
            "accept_volunteer_requests",
            "volunteers_may_decide_requests",
            "show_join_link_to_members",
        )

    def __init__(self, *args, fields, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields = {
            key: field
            for key, field in self.fields.items()
            if key in fields or key == self.token_field
        }


class JoinLinkForm(TranslationsMixin, TokenFormMixin, forms.Form):
    """The host edits permissions by key. The snapshot uses the saved role IDs."""

    token_required = False
    use_version = False
    token_extra_fields = ("code", "revoked_at", "translations")
    translated_fields = ("label",)
    label = forms.CharField(max_length=100)
    roles = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)
    active = forms.BooleanField(required=False)
    auto_approve = forms.BooleanField(required=False)

    def __init__(self, *args, instance, role_groups, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        self.fields["roles"].choices = [
            (tick.key, tick.label) for _, group in role_groups for _, tick in group
        ]
        self.add_translations(instance.tournament)


class VolunteerForm(
    QualificationFieldsMixin,
    ReviewCountsMixin,
    RefereeCardMixin,
    AvailabilityFieldsMixin,
    ConsentFieldsMixin,
    TravelTimesMixin,
):
    """Names, the role wishes ranked best first (as many as they like), the days they can help
    (the whole day or from-to times) and a few details. The e-mail is the signed-in account's. A
    join link names its roles, so the wishes only add to them. Wishing the Soccer referee role
    (or joining through a link that enlists referees) asks the referee card
    (``core.forms.referee_card``). Wishing a Document reviewer role (or joining through a link
    that gives one) asks how many of each document of its leagues they can review
    (``documents.review_offers``). Last comes the privacy notice to confirm and the two opt-in
    boxes (``core.forms.consent``); ``person`` is the record the sender already has here."""

    token = forms.CharField(required=False, widget=forms.HiddenInput)

    @staticmethod
    def application_token(tournament, person):
        if person is None:
            return snapshot_token(tournament, None)
        return snapshot_token(
            person,
            {
                **{name: getattr(person, name) for name in DETAILS},
                "status": person.status,
                "first_name": person.first_name,
                "last_name": person.last_name,
                "preferred_roles": person.preferred_roles,
                "referee_answers": person.referee_answers,
                "availability": list(
                    person.availability.order_by("pk").values_list("starts_at", "ends_at")
                ),
                "offers": offer_counts(person),
                "qualifications": initial_values(person),
                "bed": [bed.nights, bed.note] if (bed := request_of(person)) else None,
                "opt_ins": [person.retain_data_at is not None, person.other_events_at is not None],
            },
        )

    def check_application(self, tournament, user):
        """Under the tournament lock, before replacing the volunteer's details."""
        person = applicant_person(tournament, user)
        self.stale = not posted_token_matches(self.application_token(tournament, person), self.data)
        if self.stale:
            self.add_error(None, _("This application changed since you opened it."))
        return not self.stale

    first_name = forms.CharField(
        label=_("First name"),
        max_length=100,
        error_messages={"required": _("Enter your first name.")},
    )
    last_name = forms.CharField(
        label=_("Last name"),
        max_length=100,
        error_messages={"required": _("Enter your last name.")},
    )
    gender = Person._meta.get_field("gender").formfield(
        label=_("Gender"), widget=PickList(single=True, label=_("Gender"))
    )
    age = forms.IntegerField(
        label=pgettext_lazy("a person's age", "Age"),
        required=False,
        validators=Person._meta.get_field("age").validators,
        widget=forms.NumberInput(attrs={"data-field-short": ""}),
    )
    english_proficiency = forms.ChoiceField(
        required=False,
        label=_("How well do you speak English?"),
        choices=[("", "---------"), *ENGLISH_LEVELS],
        widget=PickList(single=True, label=_("How well do you speak English?")),
    )
    wish_roles = RankedChoiceField(
        queryset=Role.objects.none(),
        widget=RankedPicker(available_label=_("Roles"), picked_label=_("Your wishes")),
        label=_("Roles you would like"),
        help_text=_("Add the roles you'd like, best first."),
    )
    tshirt_size = Person._meta.get_field("tshirt_size").formfield(
        label=_("T-shirt size"), widget=PickList(single=True, label=_("T-shirt size"))
    )
    languages = SpokenLanguagesField(
        required=False,
        label=_("What other languages do you speak?"),
        widget=PickList(noun=pgettext_lazy("after a number", "languages selected"), rows=8),
        help_text=_("Every language you speak besides English."),
    )
    availability_note = Person._meta.get_field("availability_note").formfield(
        label=_("Is there something to explain about your days? (optional)"),
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="",
    )
    travelling_with_team = forms.BooleanField(
        required=False,
        label=_("I am travelling with a competing team"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    team_name = Person._meta.get_field("team_name").formfield(label=_("Team name"), help_text="")
    staying_with_team = forms.TypedChoiceField(
        required=False,
        label=_(
            "You specified you are travelling with a team. Are you also staying in the same "
            "place as that team?"
        ),
        choices=[("yes", _("Yes")), ("no", _("No"))],
        coerce=yes_no,
        empty_value=None,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    wants_bed = forms.BooleanField(
        required=False,
        label=_("I would like to request a bed in the volunteer accommodation"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    nights = forms.MultipleChoiceField(
        required=False,
        label=_("Nights"),
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    bed_note = forms.CharField(
        required=False,
        max_length=1000,
        label=_("Note about your bed (optional)"),
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    application_note = Person._meta.get_field("application_note").formfield(
        label=_("Note to the organizers"),
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_("For example your experience, or something the organizers should change."),
    )

    field_order = (
        "tshirt_size",
        "first_name",
        "last_name",
        "gender",
        "age",
        "english_proficiency",
        "languages",
        "dietary",
        "dietary_note",
        "other_limitations",
        "wish_roles",
    )

    def __init__(self, *args, tournament, join_link=None, person=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not tournament.tshirts_enabled or (
            self.is_bound and self.add_prefix("tshirt_size") not in self.data
        ):
            del self.fields["tshirt_size"]
        self.offers_beds = tournament.accommodation_enabled
        self._add_bed_request(tournament, person)
        self.asks_times = "arrival_at" in self.fields
        if self.asks_times:
            self.localize_times(tournament)
            for name in ("arrival", "departure"):
                # A new applicant starts with the tick; what someone sent, or never answered, stays.
                self.initial.setdefault(f"{name}_unknown", not self.initial.get(f"{name}_at"))
        if tournament.asks_dietary and dietary_section_present(self):
            self.fields.update(dietary_fields(own=True))
            fill_dietary_text(self)
        if registration_offered(tournament):
            self.fields.update(registration_fields())
        if tournament.start_date:
            self.fields["age"].label = gettext(
                "Age you will be when the tournament starts on %(date)s"
            ) % {"date": date_format(tournament.start_date, "DATE_FORMAT")}
        roles = wish_choices(tournament)
        # By sport, then league and name, so each sport's roles sit together. A link that already
        # signs referees up has no use for the referee wish.
        wishable = roles.order_by(_sport_rank(), F("league__order").asc(nulls_first=True), "name")
        if join_link is not None and join_link.enlists_referee:
            wishable = wishable.exclude(is_referee=True)
        self.fields["wish_roles"].queryset = wishable
        self.fields["wish_roles"].label_from_instance = wish_label
        if join_link is not None and join_link.approves_at_once:
            # The link gives its roles at once: nobody would read wishes.
            del self.fields["wish_roles"]
        else:
            # Someone who came through a join link named no wishes, and need not to change the rest.
            self.fields["wish_roles"].required = join_link is None and not (
                person is not None and person.join_link_id
            )
            self.fields["wish_roles"].widget.hints = {
                str(role.pk): text
                for role in wishable
                if (text := content.shown(role, "description"))
            }
        self.fields["languages"].offer_stored(self.initial.get("languages"))
        self.add_availability_fields(tournament)
        self.add_qualification_fields(tournament, changes_only=True)
        self.add_referee_card(tournament, roles if "wish_roles" in self.fields else [], join_link)
        self.card_wish_label = next(
            (wish_label(r) for r in roles if r.is_referee),
            shown_role_name(REFEREE_ROLE),
        )
        # A waiting application sent again replaces its numbers, those for its link's roles too.
        waits = person is not None and person.status in UNDECIDED
        self._add_review_counts(
            tournament, roles, join_link or (person.join_link if waits else None)
        )
        self.add_consent_fields(tournament, person)
        # The order of the cards on the page (people/_application_cards.html), which is also the
        # order of ``error_fields``.
        about = self.field_order.index("english_proficiency") + 1
        self.order_fields(
            [
                DAYS_FIELD,
                *(name for name in self.fields if name in self.availability_names),
                *TRAVEL_FIELDS,
                *self.field_order[:about],
                *self.qualification_names,
                *self.field_order[about:],
                *CARD_FIELDS,
                *(name for name in self.fields if name in self.review_names),
                *BED_FIELDS,
                *TRAVEL_TIMES,
                *REGISTRATION_FIELDS,
                "application_note",
                NOTICE_FIELD,
                *BOX_FIELDS,
            ]
        )

    def _add_bed_request(self, tournament, person) -> None:
        """The team question and the bed request, where the tournament offers beds. An accepted
        volunteer changes their request on the volunteer page instead (``asks_bed``)."""
        accepted = person is not None and person.status == Person.Status.APPROVED
        self.asks_bed = self.offers_beds and not accepted
        self.volunteer_page_slug = tournament.slug  # a join link's page has no ``tournament``
        if not self.offers_beds:
            del self.fields["staying_with_team"]
        elif isinstance(self.initial.get("staying_with_team"), bool):
            self.initial["staying_with_team"] = "yes" if self.initial["staying_with_team"] else "no"
        if not self.asks_bed:
            for name in BED_FIELDS:
                del self.fields[name]
            if self.offers_beds:
                # Asked with their bed, which has a form of its own.
                for name in TRAVEL_TIMES:
                    del self.fields[name]
            return
        bed = request_of(person) if person is not None else None
        self.fields["nights"].choices = [
            (night.key, night.label) for night in nights_with(tournament, bed.nights if bed else ())
        ]
        if bed is not None:
            self.initial.setdefault("wants_bed", True)
            self.initial.setdefault("nights", bed.nights)
            self.initial.setdefault("bed_note", bed.note)

    @property
    def nights_days(self) -> list[dict]:
        """The days and nights of the bed request, for ``people/_bed_request.html``."""
        return night_days(self["nights"])

    def bed_request(self) -> dict | None:
        """The nights and the note asked for (empty: no bed), as
        :func:`core.people.accommodation.record_bed_request` takes it; None when the form did
        not ask."""
        if not self.asks_bed:
            return None
        data = self.cleaned_data
        if not data["wants_bed"]:
            return {}
        return {"nights": data["nights"], "note": data["bed_note"]}

    @property
    def takes_longer(self) -> str:
        """The line above the days: what is confirmed later than the application itself."""
        if self.offers_beds and "tshirt_size" in self.fields:
            return gettext(
                "Confirming accommodation and T-shirts can often take longer than being accepted "
                "as a volunteer."
            )
        if self.offers_beds:
            return gettext(
                "Confirming accommodation can often take longer than being accepted as a volunteer."
            )
        return ""

    #: The least a Document reviewer wish asks for in total (shown in the section).
    review_min = MIN_TOTAL
    #: The ids of the roles whose documents are listed whatever is wished: the join link's.
    review_always: list = []
    #: ``{role id: league ids}`` of the roles (wishable or the link's) that review documents.
    review_covers: dict = {}
    #: The listed documents of the leagues wished for, set by ``clean``.
    review_shown: list = []

    def _add_review_counts(self, tournament, roles, join_link) -> None:
        """A number field per document a wishable or the link's Document reviewer role covers;
        each document gets ``review_role_ids``, the ids of those roles, for the page's script."""
        leagues = list(tournament.leagues.all())
        link_roles = list(join_link.roles.select_related("league")) if join_link else []
        wishable = list(roles) if "wish_roles" in self.fields else []
        covers = {role.pk: role_league_ids(role, leagues) for role in [*wishable, *link_roles]}
        self.review_covers = {pk: ids for pk, ids in covers.items() if ids}
        self.review_always = [role.pk for role in link_roles if role.pk in self.review_covers]
        league_ids = set().union(*self.review_covers.values())
        documents = reviewable_documents(tournament, league_ids) if league_ids else []
        for doc in documents:
            doc.review_role_ids = " ".join(
                str(pk) for pk, ids in self.review_covers.items() if doc.league_id in ids
            )
        self.add_review_fields(documents)

    @property
    def error_fields(self) -> list:
        """The bound fields that have errors, in page order: what ``_error_summary.html`` lists."""
        return [self[name] for name in self.fields if name in self.errors]

    def clean(self):
        cleaned = super().clean()
        if self.review_documents:
            self._clean_review_counts(cleaned)
        self.clean_availability(cleaned)
        clean_dietary(self, cleaned)
        if not cleaned.get("travelling_with_team"):
            self._errors.pop("team_name", None)
            cleaned["team_name"] = ""
        elif not cleaned.get("team_name") and "team_name" not in self._errors:
            self.add_error("team_name", _("Enter the name of the team."))
        self._clean_bed_request(cleaned)
        self.clean_times(cleaned)
        self.clean_referee_card(cleaned, cleaned.get("wish_roles") or [])
        return cleaned

    def _clean_bed_request(self, cleaned) -> None:
        """Who stays with their team asks for no bed; a request names its nights."""
        if "staying_with_team" in self.fields and not cleaned.get("travelling_with_team"):
            cleaned["staying_with_team"] = None
        if not self.asks_bed:
            return
        if cleaned.get("staying_with_team") or not cleaned.get("wants_bed"):
            for name in BED_FIELDS:
                self._errors.pop(name, None)
            cleaned.update(wants_bed=False, nights=[], bed_note="")
        elif not cleaned.get("nights") and "nights" not in self._errors:
            self.add_error("nights", _("Tick the nights you need a bed."))

    def _clean_review_counts(self, cleaned) -> None:
        """Keep the numbers of the documents of the leagues the wished (and the link's) Document
        reviewer roles cover and clear the others, errors and all; the kept ones add up to at
        least ``MIN_TOTAL``."""
        picked = {role.pk for role in cleaned.get("wish_roles") or []} | set(self.review_always)
        league_ids = set().union(*(self.review_covers.get(pk, set()) for pk in picked))
        self.review_shown = [doc for doc in self.review_documents if doc.league_id in league_ids]
        for doc in self.review_documents:
            if doc not in self.review_shown:
                name = self.review_name(doc)
                self._errors.pop(name, None)
                cleaned[name] = None
        names = [self.review_name(doc) for doc in self.review_shown]
        if not names or any(name in self._errors for name in names):
            return
        if sum(cleaned.get(name) or 0 for name in names) < MIN_TOTAL:
            self.add_error(None, _(TOO_FEW) % {"minimum": MIN_TOTAL})

    def review_counts(self) -> dict:
        """``{document: count or None}`` of the documents of the wished leagues."""
        return self.review_values(self.review_shown)

    def wishes(self) -> list[Role]:
        """The wished roles, best first."""
        return list(self.cleaned_data.get("wish_roles") or [])

    def details(self) -> dict:
        """The application fields stored on the person as sent (those the form asked for)."""
        return {name: self.cleaned_data[name] for name in DETAILS if name in self.cleaned_data}
