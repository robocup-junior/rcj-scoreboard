"""Role and past-event setup forms (split from ``core.forms.volunteer``)."""

from auditlog.models import LogEntry
from django import forms
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from core.activity.audit import created_changes, log_bulk
from core.concurrency import ModelForm
from core.forms.team import PinnedParentUniqueMixin
from core.forms.translations import TranslationsMixin
from core.i18n.content import other_languages
from core.mail.models import MailTemplate
from core.models import League, Role, VolunteerEvent
from core.people.approval_models import ApprovalMode
from core.people.names import built_in_role_name
from core.people.role_tokens import league_label, role_names
from core.people.service import BUILTIN_BY_LABEL, builtin_role_names
from core.roles import ROLES
from core.web.widgets import PickList


class _TournamentPinnedForm(PinnedParentUniqueMixin, ModelForm):
    """The view pins the tournament, never the browser."""

    pinned_field = "tournament"

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tournament = tournament


def _sport_choices():
    return [("", _("— no sport —")), *Role._meta.get_field("sport").choices]


SPORT_HELP = _(
    "For a general role: the sport whose committee may assign it, or none. A league role "
    "takes its league's sport."
)


ACCEPTANCE_HELP = _(
    "This role's own acceptance e-mail: a person who gets the role receives it instead of the "
    "general text. Written as HTML, with the placeholders of Messages, Templates, such as "
    "${first_name}, ${role_names} and ${my_page_url}. Leave subject and text empty to send the "
    "general text."
)
ACCEPTANCE_TRANSLATIONS_HELP = _(
    "Once it is saved, you can translate it under Messages, Templates."
)


class _AcceptanceTextMixin:
    """Puts the role's own acceptance e-mail (``Role.acceptance_template``) on a role form: a
    subject and a text, kept as a message template of the tournament. Both empty: the role
    sends the general text, and a text only this role had is deleted."""

    def _add_acceptance_text(self):
        text = self.instance.acceptance_template if self.instance.pk else None
        translated = other_languages(self.instance.tournament)
        self.fields["acceptance_subject"] = forms.CharField(
            label=_("Acceptance e-mail: subject"),
            required=False,
            max_length=255,
            initial=text.subject if text else "",
        )
        self.fields["acceptance_body"] = forms.CharField(
            label=_("Acceptance e-mail: text"),
            required=False,
            widget=forms.Textarea(attrs={"rows": 6}),
            initial=text.html_body if text else "",
            help_text=(
                f"{ACCEPTANCE_HELP} {ACCEPTANCE_TRANSLATIONS_HELP}"
                if translated
                else ACCEPTANCE_HELP
            ),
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
                _("An acceptance e-mail needs a subject and a text."),
            )
        return cleaned

    def save(self, commit=True):
        role = self.instance
        subject = (self.cleaned_data.get("acceptance_subject") or "").strip()
        body = (self.cleaned_data.get("acceptance_body") or "").strip()
        text = stale = role.acceptance_template
        if subject and body:
            text, stale = text or MailTemplate(tournament=role.tournament), None
            text.name = f"Role: {role.label}"[:120]  # not translated: stored
            text.subject, text.html_body = subject, body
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
        label=_("Replace by built-in role"),
        required=False,
        help_text=_(
            "If this custom role means one of the built-in roles, replace it: everyone who "
            "holds it gets the staff role instead, with its permissions. This custom role is "
            "then removed."
        ),
        widget=PickList(single=True, label=_("Replace by built-in role")),
    )

    class Meta:
        model = Role
        fields = ["league", "sport", "name", "position", "description", "beds_loc_only"]
        labels = {
            "league": _("League"),
            "sport": _("Sport"),
            "name": _("Name"),
            "position": _("Position"),
            "description": _("Description"),
        }
        help_texts = {"sport": SPORT_HELP}
        widgets = {
            "sport": PickList(single=True, label=_("Sport")),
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
            ("", _("No, keep it a custom role")),
            *((key, names[key]) for key in ROLES),
        ]
        self.fields["sport"].choices = _sport_choices()
        league_field = self.fields["league"]
        league_field.widget = PickList(single=True, label=_("League"))
        league_field.queryset = tournament.leagues.all()
        league_field.empty_label = _("— General Volunteers (no league) —")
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
        labels = {"description": _("Description")}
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
            _(
                "%(role)s is a built-in role, which every "
                "tournament already has: assign that one, so it has its effect."
            )
            % {"role": repr(builtin.label if builtin else name.strip())}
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
        raise forms.ValidationError(
            _("%(name)s is the name of another built-in role.") % {"name": repr(name.strip())}
        )
    return name


class VolunteerRoleCreateForm(TranslationsMixin, forms.Form):
    """One custom role name across any number of leagues: a role per ticked league, or
    one general role. Custom roles only label who does what; the built-in roles (with an
    effect) exist in every tournament already.
    """

    name = forms.CharField(
        label=_("Name"),
        max_length=Role._meta.get_field("name").max_length,
        help_text=_("Shown with each league's short name in front, e.g. 'RMZ Judge'."),
    )
    leagues = forms.ModelMultipleChoiceField(
        label=_("Leagues"),
        queryset=League.objects.none(),
        widget=PickList(noun=pgettext_lazy("after a number", "leagues selected")),
        required=False,
        help_text=_(
            "One role is created per ticked league. Tick none for a general role "
            "(registration desk, IT, ...), which anyone can be given."
        ),
    )
    position = forms.IntegerField(
        label=_("Position"),
        min_value=0,
        initial=0,
        help_text=Role._meta.get_field("position").help_text,
    )
    sport = forms.ChoiceField(
        label=_("Sport"),
        required=False,
        help_text=SPORT_HELP,
        widget=PickList(single=True, label=_("Sport")),
    )
    description = forms.CharField(
        label=_("Description"),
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
                self.add_error(
                    "leagues",
                    _("%(name)s already exists in: %(leagues)s.")
                    % {"name": repr(name), "leagues": abbrevs},
                )
        elif same_name.filter(league__isnull=True).exists():
            self.add_error("name", _("There is already a general role with that name."))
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
        labels = {"name": _("Name"), "year": _("Year")}
