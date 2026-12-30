"""Mail compose form and the tournament-scoped template CRUD form."""

from functools import cached_property

from django import forms
from django.urls import reverse
from django.utils.html import strip_tags

from core import audience as aud
from core.concurrency import ModelForm
from core.forms.audience import AudienceField
from core.forms.translations import TranslationsMixin
from core.i18n import content
from core.mail.language import main_texts, standard_text
from core.mail.models import MailTemplate
from core.mail.texts import DEFAULTS
from core.models import Team
from core.richtext import sanitize_host_html
from core.web.widgets import PickList, team_league_group


class MailDirectory(aud.Directory):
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


class MailComposeForm(TranslationsMixin, forms.Form):
    """Team picker + subject/body. ``teams`` is a
    plain multi-select fallback (Teams' filter-chip UI, per
    templates/team/list_all.html, has not landed yet -- no chip markup to
    reuse) scoped to the current tournament's teams in ``__init__``.

    ``mailing`` holds the message's translations (a draft, or a new one); a tournament with
    several languages gets a subject and body for each.
    """

    translated_fields = ("subject", "html_body")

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
        self.clean_translated_html(cleaned, "html_body")
        for language in self._languages:
            self._check_translation(cleaned, language)
        return cleaned

    def _check_translation(self, cleaned, language):
        subject, body = f"tr_{language}_subject", f"tr_{language}_html_body"
        if self.data.get("action") == "save_draft" or not {subject, body} <= cleaned.keys():
            return
        if bool(cleaned[subject]) != bool(cleaned[body]):
            self.add_error(
                body if cleaned[subject] else subject,
                "Fill in both the subject and the body of this language, or neither.",
            )

    def __init__(self, *args, teams, tournament=None, scope=None, mailing=None, **kwargs):
        super().__init__(*args, **kwargs)
        if mailing is not None:
            self.add_translations(mailing.tournament, mailing)
        if tournament is not None:
            field = self.fields["audience"]
            field.bind(
                tournament, reverse("tournament:audience_preview", kwargs={"slug": tournament.slug})
            )
            if scope is not None:
                field.directory = field.widget.directory = MailDirectory(tournament, scope)
        else:
            del self.fields["audience"]
        self.fields["teams"].queryset = (
            teams.select_related("league")
            .prefetch_related("contacts")
            .order_by("league__abbrev", "name")
        )
        # The older team-list form starts with every team ticked; the compose screen starts
        # from its tree instead.
        if not self.is_bound and "teams" not in self.initial:
            self.initial["teams"] = list(self.fields["teams"].queryset.values_list("pk", flat=True))


class MailTemplateForm(TranslationsMixin, ModelForm):
    """Create/edit a tournament-scoped (non-system) MailTemplate.
    ``tournament``/``is_system`` are set by the view, not exposed here —
    system templates are never editable through this form (see
    core.mail.template_views.MailTemplateEditView).

    A text the volunteer flow sends (``translated``) has a version per language of the
    tournament. A standard text nobody changed starts from the app's own translation, which is
    kept as the app's as long as it stays the same."""

    translated_fields = ("subject", "html_body")

    class Meta:
        model = MailTemplate
        fields = ["name", "topic", "subject", "html_body"]
        widgets = {
            "topic": PickList(single=True, label="Purpose"),
            "html_body": forms.Textarea(
                attrs={
                    "rows": 12,
                    "data-rich-text": "true",
                    "data-placeholder": "Write the template…",
                }
            ),
        }

    def __init__(self, *args, translated=False, topics=(), **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.purpose:  # a saved text: what it is for is fixed
            del self.fields["topic"]
        else:
            self.fields["topic"].choices = topics
            self.fields["topic"].help_text = (
                "Where it is listed. An email to teams can fill in ${team_name} and ${portal_url}; "
                "one to volunteers ${first_name}, ${league_name}, ${role_names} and ${my_page_url}."
            )
        if not translated:
            return
        template = self.instance
        self._standard = {
            (field, language): standard_text(template, field, language)
            for language in content.other_languages(template.tournament)
            for field in self.translated_fields
        }
        # A standard text saved before the tournament changed its main language is sent in the new
        # one, so it is shown in it.
        main = content.main_language(template.tournament)
        texts = main_texts(template, main)
        self.initial.update(zip(self.translated_fields, texts, strict=True))
        self.add_translations(template.tournament)
        for (field, language), text in self._standard.items():
            shown = self.fields[f"tr_{language}_{field}"]
            shown.initial = shown.initial or text

    def built_in_translation(self, field, language):
        return self._standard[field, language] if field == "subject" else ""

    def _row(self, language, text):
        row = super()._row(language, text)
        row["missing"] = row["missing"] and not self._standard[text.field, language]
        if text.field == "html_body" and row["source"]:
            row["source"] = strip_tags(row["source"].replace("</p>", "</p> ")).strip()
        return row

    def clean_html_body(self):
        return sanitize_host_html(self.cleaned_data.get("html_body", ""))

    def clean(self):
        cleaned = super().clean()
        self.clean_translated_html(cleaned, "html_body")
        for language in self._languages:
            for field in self.translated_fields:
                name, text = f"tr_{language}_{field}", self._standard[field, language]
                unsaved = not content.entry(self.instance, language, field)
                if text and unsaved and cleaned.get(name) in (text, sanitize_host_html(text)):
                    cleaned[name] = ""
        return cleaned
