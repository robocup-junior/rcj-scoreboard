"""Mail compose form and the tournament-scoped template CRUD form."""

from functools import cached_property

from django import forms
from django.urls import reverse

from core.audience import Directory
from core.concurrency import ModelForm
from core.forms.audience import AudienceField
from core.mail.models import MailTemplate
from core.mail.texts import DEFAULTS
from core.models import Team
from core.richtext import sanitize_host_html
from core.web.widgets import PickList, team_league_group


class MailDirectory(Directory):
    """The people and groups a caller may mail: only the leagues of ``scope["leagues"]``, and
    referees, volunteers and accounts only when ``scope`` allows them (what ``_scope`` of the
    compose view stores in the rule). The tree then offers nothing the caller could not send to."""

    def __init__(self, tournament, scope):
        super().__init__(tournament)
        self.allowed = set(scope.get("leagues") or [])
        self.see_referees = bool(scope.get("referees"))
        self.see_people = bool(scope.get("people"))
        self.see_volunteers = bool(scope.get("volunteers"))

    @cached_property
    def by_discipline(self):
        narrowed = {
            discipline: [lg for lg in leagues if lg.pk in self.allowed]
            for discipline, leagues in super().by_discipline.items()
        }
        return {d: leagues for d, leagues in narrowed.items() if leagues}

    @cached_property
    def teams(self):
        return {pk: v for pk, v in super().teams.items() if v[0] in self.allowed}

    @cached_property
    def referees(self):
        return super().referees if self.see_referees else {}

    @cached_property
    def referee_leagues(self):
        if not self.see_referees:
            return {}
        out = {r: ls & self.allowed for r, ls in super().referee_leagues.items()}
        return {r: ls for r, ls in out.items() if ls}

    @cached_property
    def volunteers(self):
        return super().volunteers if self.see_volunteers else {}

    @cached_property
    def volunteer_leagues(self):
        if not self.see_volunteers:
            return {}
        return {v: ls for v, ls in super().volunteer_leagues.items() if v in self.volunteers}

    @cached_property
    def accounts(self):
        return super().accounts if self.see_people else set()


class MailComposeForm(forms.Form):
    """Who gets a message and its text. ``teams`` are the teams still ticked in the recipients
    list the audience reached; ``scope`` narrows the audience (:class:`MailDirectory`)."""

    teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=PickList(group_by=team_league_group, noun="teams selected"),
        label="Recipients",
        help_text="Teams without matching contacts are skipped. Each address receives one email per selected team.",
    )
    #: The shared "who is it for" tree (P-M15b). Optional: a mail to nobody is refused when it
    #: is sent ("Nobody would get this mail"), the live list shows it before.
    audience = AudienceField(required=False, label="Who gets it")
    mentors_only = forms.BooleanField(required=False, label="Send to mentors only")
    #: Set when the text came from a saved text (the document reminder): the sent rows then
    #: carry that mail type, and the Documents hub derives "sent" from them. Only the purposes
    #: composed by hand: the volunteer texts are sent by the application flow.
    purpose = forms.ChoiceField(
        required=False,
        choices=[(purpose, purpose.label) for purpose in DEFAULTS],
        widget=forms.HiddenInput,
    )
    subject = forms.CharField(max_length=255)
    html_body = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "rows": 10,
                "data-rich-text": "true",
                "data-placeholder": "Write the email…",
            }
        ),
        label="HTML body",
        help_text="Use ${team_name}, ${team_id}, ${tournament_name}, ${league_name}, "
        "${portal_url} — substituted per recipient. Formatted with the toolbar above "
        "the box; sanitized to a safe HTML subset on save.",
    )
    plain_body = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 6}),
        required=False,
        label="Plain-text body",
        help_text="Leave blank to derive it from the HTML body (links become numbered references, [1]).",
    )

    def __init__(self, *args, teams, tournament, scope, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["audience"]
        field.bind(
            tournament, reverse("tournament:audience_preview", kwargs={"slug": tournament.slug})
        )
        field.directory = field.widget.directory = MailDirectory(tournament, scope)
        self.fields["teams"].queryset = (
            teams.select_related("league")
            .prefetch_related("contacts")
            .order_by("league__abbrev", "name")
        )


class MailTemplateForm(ModelForm):
    """Create/edit a tournament-scoped (non-system) MailTemplate.
    ``tournament``/``is_system`` are set by the view, not exposed here —
    system templates are never editable through this form (see
    core.mail.template_views.MailTemplateEditView)."""

    class Meta:
        model = MailTemplate
        fields = ["name", "subject", "html_body"]
        widgets = {
            "html_body": forms.Textarea(
                attrs={
                    "rows": 12,
                    "data-rich-text": "true",
                    "data-placeholder": "Write the template…",
                }
            )
        }

    def clean_html_body(self):
        return sanitize_host_html(self.cleaned_data.get("html_body", ""))
