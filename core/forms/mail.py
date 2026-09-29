"""Mail compose form and the tournament-scoped template CRUD form."""

from django import forms

from core.mail_models import MailTemplate
from core.models import Team
from core.richtext import sanitize_host_html


class MailComposeForm(forms.Form):
    """Team picker + subject/body + optional schedule time. ``teams`` is a
    plain multi-select fallback (Teams' filter-chip UI, per
    templates/team/list_all.html, has not landed yet -- no chip markup to
    reuse) scoped to the current tournament's teams in ``__init__``.
    """

    teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        label="Recipients",
        help_text="Teams with no mentor email on file are skipped automatically.",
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
    reserved_for = forms.DateTimeField(
        required=False,
        label="Send at (optional)",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        help_text="Leave blank to send immediately. KNOWN LIMITATION: no background "
        "scheduler exists yet, so a future time only marks the rows Queued and does "
        "NOT send them — nothing currently drains scheduled sends.",
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["teams"].queryset = (
            Team.objects.filter(league__tournament=tournament)
            .select_related("league")
            .order_by("league__abbrev", "name")
        )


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
