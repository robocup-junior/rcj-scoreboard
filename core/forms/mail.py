"""Mail compose form and the tournament-scoped template CRUD form."""

from django import forms
from django.urls import reverse

from core.forms.audience import AudienceField
from core.mail_models import MailTemplate
from core.models import Team
from core.richtext import sanitize_host_html
from core.widgets import SelectListCheckboxes


class MailComposeForm(forms.Form):
    """Team picker + subject/body. ``teams`` is a
    plain multi-select fallback (Teams' filter-chip UI, per
    templates/team/list_all.html, has not landed yet -- no chip markup to
    reuse) scoped to the current tournament's teams in ``__init__``.
    """

    teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        required=False,
        widget=SelectListCheckboxes,
        label="Recipients",
        help_text="Teams without matching contacts are skipped. Each address receives one email per selected team.",
    )
    #: The shared "who is it for" tree (P-M15b). Optional: a mail to nobody is refused when it
    #: is sent ("Nobody would get this mail"), the live list shows it before.
    audience = AudienceField(required=False, label="Who gets it")
    mentors_only = forms.BooleanField(required=False, label="Send to mentors only")
    #: Set when the text came from a saved text (hand-in link, reminder): the sent rows then
    #: carry that mail type, and the Materials hub derives "sent" from them.
    purpose = forms.ChoiceField(
        required=False, choices=MailTemplate.Purpose.choices, widget=forms.HiddenInput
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
        help_text="Leave blank to auto-derive from the HTML body.",
    )

    def clean(self):
        cleaned = super().clean()
        # The compose screen posts ``audience`` (the tree, absent when nothing is ticked) and
        # ``teams_shown``; a post with neither is the older team-list form, which needs at least
        # one team.
        if (
            self.data
            and "audience" not in self.data
            and "teams_shown" not in self.data
            and not cleaned.get("teams")
        ):
            self.add_error("teams", "Pick at least one team.")
        return cleaned

    def __init__(self, *args, teams, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        if tournament is not None:
            self.fields["audience"].bind(
                tournament, reverse("tournament:audience_preview", kwargs={"slug": tournament.slug})
            )
        else:
            del self.fields["audience"]
        self.fields["teams"].queryset = (
            teams.select_related("league")
            .prefetch_related("contacts")
            .order_by("league__abbrev", "name")
        )
        # The older team-list form starts with every team ticked; the compose screen starts
        # from its tree instead.
        if not self.is_bound and "teams" not in self.initial and "audience" not in self.initial:
            self.initial["teams"] = list(self.fields["teams"].queryset.values_list("pk", flat=True))


class MailTemplateForm(forms.ModelForm):
    """Create/edit a tournament-scoped (non-system) MailTemplate.
    ``tournament``/``is_system`` are set by the view, not exposed here —
    system templates are never editable through this form (see
    core.mail_views.MailTemplateEditView)."""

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
