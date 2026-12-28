"""Volunteer profile + the two host-configurable setup tables.

``VolunteerForm`` carries proxy fields the model has no column for: ticked experience,
assigned roles (built-in and custom, addressed by token), the days and times they can help, an
opt-in login account and how many of each document they can review (``documents.review_offers``).
The view pins ``tournament`` and calls :meth:`VolunteerForm.sync_related` after save,
inside its transaction; assignments go through ``core.people.role_tokens.assign_roles``, which turns a
staff role into an assignment of the role carrying that permission.
"""

from auditlog.models import LogEntry
from django import forms
from django.contrib.auth import get_user_model

from core.activity.audit import created_changes, log_bulk
from core.concurrency import ModelForm
from core.forms.availability import DAYS_FIELD, AvailabilityFieldsMixin
from core.forms.dietary import (
    DIETARY_FIELDS,
    clean_dietary,
    dietary_fields,
    dietary_section_present,
    fill_dietary_text,
)
from core.forms.qualification_fields import QualificationFieldsMixin, initial_values
from core.forms.spoken import SpokenLanguagesField
from core.forms.team import PinnedParentUniqueMixin
from core.forms.translations import TranslationsMixin
from core.i18n.content import other_languages
from core.mail.models import MailTemplate
from core.models import League, Person, Role, VolunteerEvent
from core.people.accommodation import astray_pks, astray_warnings
from core.people.applications import HOST_OR_COMMITTEE, offered_roles
from core.people.approval_models import ApprovalMode
from core.people.assign_warnings import gained_warnings
from core.people.availability import availability_problems, save_days, uncovered_assignments
from core.people.default_roles import default_keys_given_by, may_move_account
from core.people.models import next_external_id
from core.people.names import built_in_role_name
from core.people.qualification_service import save_values
from core.people.referee_loss import referee_loss_to_confirm
from core.people.role_tokens import (
    assign_roles,
    assigned_tokens,
    editable_options,
    group_options,
    guarded_tokens,
    league_label,
    role_names,
)
from core.people.service import (
    BUILTIN_BY_LABEL,
    account_for_email,
    builtin_role_names,
    may_edit_roles,
    review_drop_warning,
    set_account,
)
from core.roles import ROLES
from core.web.widgets import PickList
from documents.review_offers import (
    ReviewCountsMixin,
    offer_counts,
    person_documents,
    save_offers,
)
from soccer.referees.assignments import unassign_from
from soccer.referees.experience import fill_level_if_blank


class _TournamentPinnedForm(PinnedParentUniqueMixin, ModelForm):
    """The view pins the tournament, never the browser."""

    pinned_field = "tournament"

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tournament = tournament


def _sport_choices():
    return [("", "— no sport —"), *Role._meta.get_field("sport").choices]


SPORT_HELP = (
    "For a general role: the sport whose committee may assign it, or none. A league role "
    "takes its league's sport."
)


ACCEPTANCE_HELP = (
    "This role's own acceptance e-mail: a person who gets the role receives it instead of the "
    "general text. Written as HTML, with the placeholders of Messages, Templates, such as "
    "${first_name}, ${role_names} and ${my_page_url}. Leave subject and text empty to send the "
    "general text."
)
ACCEPTANCE_TRANSLATIONS_HELP = " Once it is saved, you can translate it under Messages, Templates."


class _AcceptanceTextMixin:
    """Puts the role's own acceptance e-mail (``Role.acceptance_template``) on a role form: a
    subject and a text, kept as a message template of the tournament. Both empty: the role
    sends the general text, and a text only this role had is deleted."""

    def _add_acceptance_text(self):
        text = self.instance.acceptance_template if self.instance.pk else None
        translated = other_languages(self.instance.tournament)
        self.fields["acceptance_subject"] = forms.CharField(
            label="Acceptance e-mail: subject",
            required=False,
            max_length=255,
            initial=text.subject if text else "",
        )
        self.fields["acceptance_body"] = forms.CharField(
            label="Acceptance e-mail: text",
            required=False,
            widget=forms.Textarea(attrs={"rows": 6}),
            initial=text.html_body if text else "",
            help_text=ACCEPTANCE_HELP + (ACCEPTANCE_TRANSLATIONS_HELP if translated else ""),
        )

    def token_values(self, obj):
        # The text is its own row: a change to it alone must refuse an older page too.
        values = super().token_values(obj)
        text = obj.acceptance_template
        values["acceptance_email"] = (
            [text.subject, text.html_body, text.translations] if text else None
        )
        return values

    def clean(self):
        cleaned = super().clean()
        subject = (cleaned.get("acceptance_subject") or "").strip()
        body = (cleaned.get("acceptance_body") or "").strip()
        if bool(subject) != bool(body):
            self.add_error(
                "acceptance_subject" if body else "acceptance_body",
                "An acceptance e-mail needs a subject and a text.",
            )
        return cleaned

    def save(self, commit=True):
        role = self.instance
        subject = (self.cleaned_data.get("acceptance_subject") or "").strip()
        body = (self.cleaned_data.get("acceptance_body") or "").strip()
        text = stale = role.acceptance_template
        if subject and body:
            text, stale = text or MailTemplate(tournament=role.tournament), None
            text.name, text.subject, text.html_body = f"Role: {role.label}"[:120], subject, body
            text.save()
        role.acceptance_template = None if stale else text
        saved = super().save(commit)
        if stale is not None and not Role.objects.filter(acceptance_template=stale).exists():
            stale.delete()
        return saved


class _RoleTranslationsMixin(TranslationsMixin):
    """A role's name and description in the tournament's other languages."""

    def built_in_translation(self, field, language):
        return built_in_role_name(self._translated.name, language) if field == "name" else ""


class VolunteerRoleForm(_AcceptanceTextMixin, _RoleTranslationsMixin, _TournamentPinnedForm):
    """Edit one role. New roles go through :class:`VolunteerRoleCreateForm`.

    A custom role that means one of the staff roles can be replaced by it
    (``merge_into``): its holders get the staff role and this role is deleted, applied
    by the view through ``core.people.role_tokens.merge_into_builtin``. A built-in role (one carrying a
    permission, or the referee role) only gets a new name or position: what it carries
    (``permission``, ``is_referee``), its sport and league stay. Organizers only.
    """

    merge_into = forms.ChoiceField(
        label="Replace by built-in role",
        required=False,
        help_text=(
            "If this custom role means one of the built-in roles, replace it: everyone who "
            "holds it gets the staff role instead, with its permissions. This custom role is "
            "then removed."
        ),
        widget=PickList(single=True, label="Replace by built-in role"),
    )

    class Meta:
        model = Role
        fields = ["league", "sport", "name", "position", "description", "beds_loc_only"]
        help_texts = {"sport": SPORT_HELP}
        widgets = {
            "sport": PickList(single=True, label="Sport"),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self._add_acceptance_text()
        self.add_translations(tournament)
        if tournament.approval_mode != ApprovalMode.INTERNATIONAL:
            del self.fields["beds_loc_only"]  # the LOC confirms alone anyway
        if self.instance.is_referee or self.instance.permission:
            for name in ("league", "sport", "merge_into"):
                del self.fields[name]
            return
        names = role_names(tournament)
        self.fields["merge_into"].choices = [
            ("", "No, keep it a custom role"),
            *((key, names[key]) for key in ROLES),
        ]
        self.fields["sport"].choices = _sport_choices()
        league_field = self.fields["league"]
        league_field.widget = PickList(single=True, label="League")
        league_field.queryset = tournament.leagues.all()
        league_field.empty_label = "— General Volunteers (no league) —"
        league_field.label_from_instance = league_label

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("league"):
            cleaned["sport"] = cleaned["league"].league_type  # a league role takes its sport
        # Replacing it deletes the name, so only a kept name must not pose as a built-in.
        if "name" in cleaned and not cleaned.get("merge_into"):
            check = _builtin_name if self.instance.permission else _custom_name
            try:
                check(cleaned["name"], self.instance.tournament, exclude=self.instance.pk)
            except forms.ValidationError as exc:
                self.add_error("name", exc)
        return cleaned


class RoleDescriptionForm(_RoleTranslationsMixin, _TournamentPinnedForm):
    """What a junior exec changes on any role: its description (``core.people.role_edit``)."""

    class Meta:
        model = Role
        fields = ["description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.add_translations(tournament)


class RoleRulesForm(_AcceptanceTextMixin, RoleDescriptionForm):
    """What a committee member changes on a role of their sport: its description and its own
    acceptance e-mail (its requirements are the view's formset, ``core.forms.role_requirements``).
    Organizers use :class:`VolunteerRoleForm`, which also renames, moves and merges the role.
    """

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self._add_acceptance_text()


def _custom_name(name: str, tournament, *, exclude=None) -> str:
    """A custom role may not pose as a built-in one: it would look the same and do nothing.
    ``exclude``: the pk of the role being renamed."""
    if name.strip().lower() in builtin_role_names(tournament, exclude=exclude):
        builtin = BUILTIN_BY_LABEL.get(name.strip().lower())
        raise forms.ValidationError(
            f"{builtin.label if builtin else name.strip()!r} is a built-in role, which every "
            "tournament already has: assign that one, so it has its effect."
        )
    return name


def _builtin_name(name: str, tournament, *, exclude) -> str:
    """A built-in role (``exclude``: its pk) may be renamed, but never to the name of another
    built-in role, which would make two look the same."""
    own = Role.objects.get(pk=exclude)
    preset = ROLES[own.permission]
    taken = builtin_role_names(tournament, exclude=exclude) - {
        own_name.lower() for own_name in (preset.label, preset.display_label)
    }
    if name.strip().lower() in taken:
        raise forms.ValidationError(f"{name.strip()!r} is the name of another built-in role.")
    return name


class VolunteerRoleCreateForm(TranslationsMixin, forms.Form):
    """One custom role name across any number of leagues: a role per ticked league, or
    one general role. Custom roles only label who does what; the built-in roles (with an
    effect) exist in every tournament already.
    """

    name = forms.CharField(
        max_length=Role._meta.get_field("name").max_length,
        help_text="Shown with each league's short name in front, e.g. 'RMZ Judge'.",
    )
    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=PickList(noun="leagues selected"),
        required=False,
        help_text=(
            "One role is created per ticked league. Tick none for a general role "
            "(registration desk, IT, ...), which anyone can be given."
        ),
    )
    position = forms.IntegerField(
        min_value=0,
        initial=0,
        help_text=Role._meta.get_field("position").help_text,
    )
    sport = forms.ChoiceField(
        required=False, help_text=SPORT_HELP, widget=PickList(single=True, label="Sport")
    )
    description = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=Role._meta.get_field("description").help_text,
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.fields["leagues"].queryset = tournament.leagues.all()
        self.fields["leagues"].label_from_instance = league_label
        self.fields["sport"].choices = _sport_choices()
        self.add_translations(tournament, Role())

    def clean_name(self):
        return _custom_name(self.cleaned_data["name"].strip(), self.tournament)

    def clean(self):
        cleaned = super().clean()
        name = cleaned.get("name")
        if not name or "leagues" not in cleaned:
            return cleaned
        # The unique constraints would only catch these one at a time, mid-create.
        same_name = self.tournament.roles.filter(name=name)
        leagues = cleaned["leagues"]
        if leagues:
            taken = same_name.filter(league__in=leagues).select_related("league")
            if taken:
                abbrevs = ", ".join(role.league.abbrev for role in taken)
                self.add_error("leagues", f"{name!r} already exists in: {abbrevs}.")
        elif same_name.filter(league__isnull=True).exists():
            self.add_error("name", "There is already a general role with that name.")
        return cleaned

    def save(self) -> list[Role]:
        data = self.cleaned_data
        roles = [
            Role(
                tournament=self.tournament,
                league=league,
                sport=league.league_type if league else data.get("sport", ""),
                name=data["name"],
                position=data["position"],
                description=data["description"],
            )
            for league in (list(data["leagues"]) or [None])
        ]
        for role in roles:
            role.translations = self.merged_translations(role)
        Role.objects.bulk_create(roles)
        # bulk_create skips auditlog: one CREATE entry per league's role.
        log_bulk(roles, action=LogEntry.Action.CREATE, changes_for=created_changes)
        return roles


class VolunteerEventForm(_TournamentPinnedForm):
    class Meta:
        model = VolunteerEvent
        fields = ["name", "year"]


class VolunteerForm(
    QualificationFieldsMixin, ReviewCountsMixin, AvailabilityFieldsMixin, _TournamentPinnedForm
):
    disciplines = forms.MultipleChoiceField(
        required=False,
        label="Which of Soccer, Rescue and OnStage do they help with?",
        widget=PickList(rows=4),
        help_text=(
            "Soccer, Rescue and OnStage: the volunteer list sorts and filters by them. Most "
            "volunteers help with one."
        ),
    )
    experience = forms.ModelMultipleChoiceField(
        queryset=VolunteerEvent.objects.none(),
        widget=PickList(noun="past tournaments selected"),
        required=False,
        label="RoboCup experience",
        help_text="Tick every past tournament this volunteer worked at.",
    )
    languages = SpokenLanguagesField(
        required=False, widget=PickList(noun="languages selected", rows=8)
    )
    assigned_roles = forms.MultipleChoiceField(
        widget=PickList(noun="roles selected"),
        required=False,
        help_text=(
            "The roles this volunteer actually got, regardless of what they asked for. "
            "Built-in roles take effect: a staff role gives their sign-in account its permissions."
        ),
    )
    link_account = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        label="Give this person a sign-in account",
        help_text=(
            "Links (or creates) the account for the email above, so they can sign in "
            "to this tournament. Once linked, the account stays with this person even "
            "if the email is edited. Leave off to keep them unlinked."
        ),
    )
    confirm_reviews = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        label="Save anyway: they lose their document review assignments",
    )
    confirm_referee = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        label="Save anyway: their referee record is deleted",
    )
    confirm_availability = forms.ChoiceField(
        required=False,
        choices=[
            ("unassign", "Save and unassign them from these matches"),
            ("keep", "Save anyway: their assigned matches stay, outside these hours"),
        ],
        widget=forms.RadioSelect,
        label="Their assigned matches outside these hours",
    )

    # Said after saving: what the newly given roles ask for that the person lacks, and a
    # hand-picked bed block that a role change left astray.
    role_notes = ()

    class Meta:
        model = Person
        fields = [
            "external_id",
            "first_name",
            "last_name",
            "email",
            "gender",
            "age",
            "country",
            "english_proficiency",
            "tshirt_size",
            "languages",
            "dietary",
            "dietary_note",
            "other_limitations",
            "notes",
            "preferences",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "preferences": forms.Textarea(attrs={"rows": 3}),
            "gender": PickList(single=True, label="Gender"),
            "country": PickList(single=True, rows=8, label="Country"),
            "english_proficiency": PickList(single=True, label="English proficiency"),
            "tshirt_size": PickList(single=True, label="T-shirt size"),
        }

    def __init__(
        self, *args, tournament, actor=None, sport="", referee_hours=True, dietary=False, **kwargs
    ):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.actor = actor
        #: Whether ``actor`` may take hours from a referee's assigned matches (Soccer
        #: ``referees.manage``), as the referee calendar and the referee import allow.
        self.referee_hours = referee_hours
        #: The matches a referee manager chose to unassign the referee from (hours closed
        #: under them), filled by ``clean()``.
        self.unassign_match_ids: list[int] = []
        #: The match ids the unassign question named, comma-separated: posted back with the
        #: answer, so a match assigned after the question asks again.
        self.unassign_shown = self.data.get("unassign_shown", "") if self.is_bound else ""
        self.unassigned: list = []
        # An organizer (or no actor: scripts, tests) sets everything. Anyone else (a sport's
        # committee adding a person) offers only the roles it may give, never sees the notes,
        # and adds the person to its ``sport``.
        self.organizer = actor is None or may_edit_roles(actor, tournament)
        self.sport = "" if self.organizer else sport
        self.leagues = list(tournament.leagues.all())
        # Evaluated once: the form reads each option's role by its token.
        self.options = editable_options(tournament, self.sport, organizer=self.organizer)
        if not self.organizer:
            # Only what the Decide picker would offer them for a person of their sport.
            offered = {
                role.permission or str(role.pk)
                for role in offered_roles(actor, tournament, HOST_OR_COMMITTEE)
            }
            self.options = [option for option in self.options if option.token in offered]
        self._scope = None if self.organizer else {option.token for option in self.options}
        # A committee that could not give every role the person holds may not move their account.
        self.account_locked = bool(
            not self.organizer
            and self.instance.pk is not None
            and not may_move_account(actor, self.instance)
        )
        if not tournament.tshirts_enabled:
            del self.fields["tshirt_size"]  # the tournament gives no T-shirt: nothing to ask
        elif self.is_bound and (size := self.add_prefix("tshirt_size")) not in self.data:
            # A page opened while the tournament gave no T-shirt posts no size: read it as the
            # stored size (the size list shows that one ticked), never as a blank one.
            self.data = self.data.copy()
            self.data[size] = self.instance.tshirt_size
        for name in ("gender", "country", "english_proficiency", "tshirt_size"):
            if name not in self.fields:
                continue
            # An empty single pick names its none row, never Django's "---------".
            choices = list(self.fields[name].choices)
            if choices and choices[0][0] == "":
                self.fields[name].choices = [("", "Not given"), *choices[1:]]
        # Dietary requirements: asked by the tournament, and seen only by those who manage the
        # volunteers (``dietary``, the view's check); a form without them leaves them as they are.
        if tournament.asks_dietary and dietary and dietary_section_present(self):
            self.fields.update(dietary_fields(own=False))
            fill_dietary_text(self)
        else:
            for name in DIETARY_FIELDS:
                del self.fields[name]
        self.fields["languages"].offer_stored(self.instance.languages)
        self.fields["experience"].queryset = tournament.volunteer_events.all()
        self.add_availability_fields(tournament, self.instance)
        self.add_qualification_fields(tournament, self.instance)
        self.fields[DAYS_FIELD].label = "Days they can help"
        self.fields[DAYS_FIELD].help_text = (
            "Tick the days they can help. Referee planning and the referee calendar read these. "
            "A day without times is the whole day; days with several windows stay as they are "
            "until you change them."
        )
        # One searchable pick list, grouped: general roles, each sport's, then each league's.
        self.fields["assigned_roles"].choices = [
            (group.label, [(o.token, o.label) for o in group.options])
            for group in group_options(self.options, self.leagues)
        ]
        self.fields["disciplines"].choices = list(League.Type.ordered_choices())
        self.fields["disciplines"].initial = self.instance.discipline_list
        if not self.organizer:
            del self.fields["notes"]
            if self.sport:
                del self.fields["disciplines"]
        self._shown = set()
        self.shown_roles = []
        self._unlink = False

        volunteer = self.instance
        if volunteer.pk is not None:
            held = assigned_tokens([volunteer])[volunteer.pk]
            if self._scope is not None:
                held &= self._scope
            guarded = guarded_tokens(self.options)
            #: The role tokens this page shows (it posts them back as ``shown_roles``); only a
            #: change against these is meant, so a page opened before a role was given never
            #: takes it away (the referee role least of all: it holds the referee record). A
            #: page shown again after an error shows the ones its first page posted.
            self.shown_roles = sorted(held & guarded)
            posted = self.data.getlist("shown_roles") if hasattr(self.data, "getlist") else []
            self._shown = set(posted) & guarded if posted else set(self.shown_roles)
            if posted:
                self.shown_roles = sorted(self._shown)
            initial = {
                "experience": list(volunteer.experience.values_list("pk", flat=True)),
                "assigned_roles": sorted(held),
                "link_account": volunteer.user_id is not None,
            }
            for name, value in initial.items():
                self.fields[name].initial = value
            if self.account_locked:
                del self.fields["link_account"]
            # How many of each document they can review: of their reviewer roles' and wishes'
            # leagues (a committee: its sport's), with what they entered (Ruling AX).
            self.add_review_fields(person_documents(volunteer, self.sport), offer_counts(volunteer))
        else:
            # The tournament's default roles come pre-ticked (#413), with the login account
            # they need; the host sees them and can untick any.
            defaults = default_keys_given_by(tournament, actor)
            if defaults:
                self.fields["assigned_roles"].initial = defaults
                self.fields["link_account"].initial = True
                self.fields[
                    "assigned_roles"
                ].help_text += " Pre-ticked: this tournament's default roles (tournament settings)."
            # A suggestion, not a reservation: the host may overwrite or clear it, and the
            # unique constraint still has the last word if two hosts add at once.
            self.fields["external_id"].initial = next_external_id(tournament)
            self.fields["external_id"].help_text = (
                "Suggested: the next free number. Overwrite it with the id from the "
                "system this person came from, or clear it."
            )

    def discipline_warning(self) -> str:
        """Said after saving when more than one discipline is ticked (it still saves)."""
        if len(self.cleaned_data.get("disciplines") or []) > 1:
            return (
                "Saved with more than one of Soccer, Rescue and OnStage. A volunteer rarely helps with more than "
                "one: check that this is right."
            )
        return ""

    def clean_email(self):
        """A new e-mail moves the person's sign-in to another account: only for whoever could
        give every role they hold (``core.people.default_roles.may_move_account``, Ruling AA)."""
        email = self.cleaned_data.get("email") or ""
        if (
            self.instance.pk is not None
            and self.actor is not None
            and email.strip().lower() != (self.instance.email or "").lower()
            and not may_move_account(self.actor, self.instance)
        ):
            raise forms.ValidationError(
                "This person holds roles you cannot give, so only an organizer can change "
                "their sign-in email."
            )
        return email

    def _taken(self, **lookup) -> bool:
        """Another volunteer in this tournament already holds ``lookup``."""
        return (
            Person.objects.filter(tournament=self.instance.tournament, **lookup)
            .exclude(pk=self.instance.pk or 0)
            .exists()
        )

    def clean(self):
        cleaned = super().clean()
        clean_dietary(self, cleaned)

        # Field-level twins of the partial unique constraints, which would otherwise
        # surface as non-field errors.
        email = (cleaned.get("email") or "").strip().lower()
        if email and self._taken(email__iexact=email):
            self.add_error(
                "email", "Another volunteer in this tournament already uses that email address."
            )
        external_id = (cleaned.get("external_id") or "").strip()
        if external_id and self._taken(external_id__iexact=external_id):
            self.add_error(
                "external_id", "Another volunteer in this tournament already has that id."
            )
        if not self.account_locked:
            self._clean_link_account(cleaned, email)
            self._clean_unlink(cleaned)
        self.clean_availability(cleaned)
        self._clean_availability_change(cleaned)
        self._clean_referee_loss(cleaned)
        return cleaned

    def _clean_referee_loss(self, cleaned) -> None:
        """Taking away the last referee role deletes the referee record
        (:mod:`core.people.referee_loss`): only with ``confirm_referee`` ticked."""
        person = self.instance
        if self.errors or person.pk is None or cleaned.get("confirm_referee"):
            return
        tokens = cleaned.get("assigned_roles") or ()
        if loss := referee_loss_to_confirm(person, tokens, shown=self._shown, scope=self._scope):
            self.add_error(
                "confirm_referee", f"{loss} Tick the box to save anyway, or keep the role."
            )

    def token_values(self, obj):
        # Grants protected by shown_roles are merged independently.
        values = super().token_values(obj)
        # Whether or not the tournament gives T-shirts now: a page opened while it gave none
        # still matches once they are switched on (that post keeps the stored size). The parts
        # are matched by position, so the size goes last either way.
        values.pop("tshirt_size", None)
        values["tshirt_size"] = obj.tshirt_size
        if self.is_bound:
            roles = assigned_tokens([obj])[obj.pk]
            if self._scope is not None:
                roles &= self._scope
        else:
            roles = set(self.fields["assigned_roles"].initial)
        values["assigned_roles"] = sorted(roles - guarded_tokens(self.options))
        if "disciplines" in self.fields:
            values["disciplines"] = obj.discipline_list
        if "link_account" in self.fields:
            values["account"] = obj.user_id
        return {
            **values,
            "days": sorted((row.starts_at, row.ends_at) for row in obj.availability.all()),
            "reviews": sorted(offer_counts(obj).items()),
            "qualifications": initial_values(obj),
        }

    @property
    def stale_changes(self) -> list[tuple[str, str]]:
        """``(label, value)`` of the person's own fields this post sets to something other than
        what is stored now, so a refused save can be entered again."""
        skip = {
            "assigned_roles",
            "confirm_availability",
            "confirm_referee",
            "confirm_reviews",
            DAYS_FIELD,
        }
        found = []
        for name in self.changed_data:
            if name in skip or name.startswith(("from_", "to_")) or name not in self.fields:
                continue
            values = self.data.getlist(name) if hasattr(self.data, "getlist") else [self.data[name]]
            found.append((self.fields[name].label or name, ", ".join(v for v in values if v)))
        return found

    def _clean_availability_change(self, cleaned) -> None:
        """Require permission and confirmation to leave an assigned match uncovered: the
        error names the matches, and a referee manager saves by unassigning the referee from
        them or by keeping them assigned outside the hours."""
        person = self.instance
        if self.errors or person.pk is None:
            return
        changed = self.availability_changed_days()
        if not changed:
            return
        problems = availability_problems(person, self.availability_picks(), changed)
        if problems and not self.referee_hours:
            self.add_error(
                DAYS_FIELD,
                f"{'; '.join(problems[:3])}. Only the organizers and the Soccer committee take "
                "hours from under an assigned match: keep those hours.",
            )
            return
        if not problems:
            return
        choice = cleaned.get("confirm_availability")
        # Bound to the matches the question named (posted back as ``unassign_shown``), as the
        # referee card's unassign step is: a match assigned since then asks again.
        current = [
            row.match_id
            for row in uncovered_assignments(person, self.availability_picks(), changed)
        ]
        shown = {int(pk) for pk in self.unassign_shown.split(",") if pk.isdigit()}
        if not choice:
            self.unassign_shown = ",".join(map(str, current))
            self.add_error(
                "confirm_availability",
                f"{'; '.join(problems)}. Choose whether to unassign them from these matches "
                "or keep them assigned, or keep those hours.",
            )
        elif choice == "unassign" and not set(current) <= shown:
            self.unassign_shown = ",".join(map(str, current))
            self.add_error(
                "confirm_availability",
                f"{'; '.join(problems)}. The list changed since you chose: choose again whether "
                "to unassign them from these matches or keep them assigned, or keep those hours.",
            )
        elif choice == "unassign":
            self.unassign_match_ids = current

    def _clean_unlink(self, cleaned) -> None:
        """Unlinking the account drops the review assignments their reviewer roles gave it
        (``core.people.service.set_account``): only with ``confirm_reviews`` ticked."""
        person = self.instance
        if self.errors or person.pk is None or person.user_id is None:
            return
        if cleaned.get("link_account"):
            return
        warning = review_drop_warning(person)
        if warning and not cleaned.get("confirm_reviews"):
            self.add_error(
                "confirm_reviews",
                f"{warning} Tick the box to save anyway, or keep the account linked.",
            )

    def _clean_link_account(self, cleaned, email: str) -> None:
        # Only a staff role newly ticked needs the account: one held already stays as it is (an
        # e-mail-less referee keeps the referee role the referee import gave them).
        staff = [
            option.label
            for option in self.options
            if option.builtin
            and option.token in (cleaned.get("assigned_roles") or ())
            and option.token not in self._shown
        ]
        if staff and not cleaned.get("link_account"):
            self.add_error(
                "link_account",
                f"{', '.join(staff)} "
                f"{'is a staff role' if len(staff) == 1 else 'are staff roles'}, given to a "
                "sign-in account: keep this ticked, or untick the staff roles.",
            )
        if not cleaned.get("link_account"):
            return
        if not email:
            self.add_error(
                "link_account", "Add an email address first: the account is keyed on it."
            )
        elif self.instance.user_id is None:
            # Only a first link looks the account up by email; a linked volunteer keeps theirs.
            account = get_user_model().objects.filter(email__iexact=email).first()
            if account is not None and self._taken(user=account):
                self.add_error(
                    "link_account",
                    "That account is already linked to another volunteer in this tournament.",
                )

    def save(self, commit=True):
        # Unlinking waits for sync_related: the staff roles shown are revoked from the
        # account still linked, which needs the link to exist until then.
        if "disciplines" in self.fields:
            self.instance.set_disciplines(self.cleaned_data.get("disciplines") or [])
        elif not self.instance.discipline_list:
            # A committee adds its own sport to a person who has none; the sports a person
            # already helps in are not its to change.
            self.instance.set_disciplines([self.sport])
        self._unlink = not self.account_locked and not self.cleaned_data.get("link_account")
        account = None
        if not self._unlink and not self.account_locked and self.instance.user_id is None:
            # Looked up again: the address may have signed up since clean() ran. A linked
            # volunteer keeps their account, so editing the email never strands its grants.
            account = account_for_email(self.cleaned_data["email"])
        saved = super().save(commit=commit)
        if account is not None and commit:
            set_account(saved, account)
        return saved

    def sync_related(self, volunteer, *, granted_by) -> list[str]:
        """Write the proxy fields; called inside the view's transaction.

        Returns the staff role keys newly granted (``core.people.role_tokens.assign_roles``).
        """
        data = self.cleaned_data
        volunteer.experience.set(data["experience"])
        save_days(volunteer, self.availability_picks(), days=self.availability_changed_days())
        referee = getattr(volunteer, "referee", None)
        if referee is not None:
            fill_level_if_blank(referee)  # more past tournaments ticked: a blank level follows
            if self.unassign_match_ids:
                self.unassigned = unassign_from(referee, self.unassign_match_ids)
        save_offers(volunteer, self.review_values(self.review_documents))
        save_values(volunteer, self.qualification_values())
        astray = astray_pks(volunteer.tournament, [volunteer])
        held = assigned_tokens([volunteer])
        newly_granted = assign_roles(
            volunteer, data["assigned_roles"], by=granted_by, shown=self._shown, scope=self._scope
        )
        self.role_notes = [
            *gained_warnings(volunteer.tournament, [volunteer], held),
            *astray_warnings(volunteer.tournament, [volunteer], astray),
        ]
        if self._unlink and volunteer.user_id is not None:
            set_account(volunteer, None)
        return newly_granted
