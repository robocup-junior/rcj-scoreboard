"""The tab Form of Volunteer applications (glossary "Volunteer application"): the form as a
volunteer sees it, its settings and the texts organizers may put in their own words."""

from dataclasses import replace

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import TemplateView, View

from core.forms.form_texts import INTRODUCTION, Card, FormTextForm, Row
from core.forms.join import VolunteerForm
from core.forms.notice import NoticeForm
from core.forms.volunteer_form_settings import VolunteerFormSettingsForm
from core.i18n import content
from core.mixins import CapabilityRequiredMixin
from core.people.consent import current_notice, notice_mail_recipients
from core.people.form_text_models import FormText
from core.roles import Cap
from core.views.application_settings import _SettingsWrite
from core.views.applications import application_tabs


def _languages(tournament) -> list[str]:
    return [content.main_language(tournament), *content.other_languages(tournament)]


def _picked_language(request, tournament) -> str:
    languages = _languages(tournament)
    asked = request.GET.get("language")
    return asked if asked in languages else languages[0]


def _new_form(tournament) -> VolunteerForm:
    """The form of someone who has not applied and is not signed in."""
    return VolunteerForm(tournament=tournament, signed_out=True)


def _text_cards(tournament, form) -> list:
    """The texts of ``form`` (:func:`_new_form`) by card. A card that only a join link still shows
    comes last: Refereeing, and the documents someone can review."""
    links = list(tournament.join_links.filter(active=True).prefetch_related("roles"))
    cards = list(form.text_cards)
    if not form.has_card:
        cards += _linked_referee_card(tournament, links)
    if not form.review_documents:
        cards += _linked_review_card(tournament, links)
    return cards


def _card(form, name) -> Card:
    return next(card for card in form.text_cards if card.rows[0].key == f"card.{name}")


def _linked_review_card(tournament, links) -> list[Card]:
    for link in links:
        linked = VolunteerForm(tournament=tournament, join_link=link)
        if linked.review_documents:
            return [_card(linked, "review_counts")]
    return []


def _linked_referee_card(tournament, links) -> list[Card]:
    enlisting = [link for link in links if link.enlists_referee]
    if not enlisting:
        return []
    # Best one that uses the normal help text: one that approves without the role has its own.
    link = min(enlisting, key=lambda link: link.approves_at_once and not link.gives_referee)
    linked = VolunteerForm(tournament=tournament, join_link=link)
    card = _card(linked, "referee_card")
    if linked.offer_only:  # the help text says what this link does, and has no own wording
        card = replace(card, rows=[row for row in card.rows if row.key != "leagues.help"])
    return [card]


class ApplicationFormView(CapabilityRequiredMixin, TemplateView):
    template_name = "people/applications_form.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        names = dict(settings.LANGUAGES)
        with translation.override(content.main_language(tournament)):
            form = _new_form(tournament)
            text_cards = [
                {"title": str(card.title), "rows": [row.fixed() for row in card.rows]}
                for card in _text_cards(tournament, form)
            ]
        kwargs.setdefault("settings_form", VolunteerFormSettingsForm(instance=tournament))
        return super().get_context_data(
            tabs=application_tabs(self, "form"),
            languages=[{"code": code, "name": names[code]} for code in _languages(tournament)],
            shown_language=_picked_language(self.request, tournament),
            introduction=form.introduction,
            text_cards=text_cards,
            notice_form=NoticeForm(tournament=tournament),
            notice_shown=current_notice(tournament),
            notice_mail_count=len(notice_mail_recipients(tournament)),
            **kwargs,
        )


@method_decorator(xframe_options_sameorigin, name="dispatch")
class ApplicationFormPreviewView(CapabilityRequiredMixin, View):
    """The form in one of the tournament's languages, for the frame on the Form tab. Rendered
    without the request: with it the page would use up the organizer's waiting messages and
    reminders, which belong on their next full page."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def get(self, request, *args, **kwargs):
        with translation.override(_picked_language(request, self.tournament)):
            return HttpResponse(
                render_to_string(
                    "people/applications_form_preview.html",
                    {"form": _new_form(self.tournament), "join_tournament": self.tournament},
                )
            )


class ApplicationFormSettingsView(_SettingsWrite, ApplicationFormView):
    """What the form asks and offers. Refused settings show the tab again as they were typed."""

    done = "tournament:applications_form"

    def _apply(self, request, tournament):
        form = VolunteerFormSettingsForm(request.POST, instance=tournament)
        if form.is_valid():
            form.save()
            messages.success(request, _("Saved the settings of the volunteer form."))
        elif form.stale:
            return self._conflict(request, form)
        else:
            return self.render_to_response(
                self.get_context_data(settings_form=form), status=form.invalid_status
            )


class FormTextView(_SettingsWrite):
    """One text of the form: its wording in the tournament's languages. ``reset`` deletes the
    tournament's own wording."""

    http_method_names = ["get", "post"]
    required_caps = Cap.TOURNAMENT_SETTINGS
    done = "tournament:applications_form"

    @cached_property
    def row(self) -> Row:
        """The text as the form has it, in the tournament's main language."""
        return self._row_in(content.main_language(self.tournament))

    def _built_in_translations(self) -> dict[str, str]:
        """The app's own text in each other language of the tournament it is translated into."""
        languages = content.other_languages(self.tournament)
        texts = {language: self._row_in(language).built_in for language in languages}
        return {code: text for code, text in texts.items() if text != self.row.built_in}

    def _row_in(self, language) -> Row:
        key = self.kwargs["key"]
        if key == INTRODUCTION:
            return Row(key, INTRODUCTION, "", "", False)
        with translation.override(language):
            for card in _text_cards(self.tournament, _new_form(self.tournament)):
                for row in card.rows:
                    if row.key == key:
                        return row.fixed()
        raise Http404("The form has no such text.")  # not translated

    def _form(self, tournament, data=None) -> FormTextForm:
        stored = tournament.form_texts.filter(key=self.row.key).first()
        blank = FormText(tournament=tournament, key=self.row.key, text=self.row.built_in)
        return FormTextForm(
            data,
            instance=stored or blank,
            kind=self.row.kind,
            built_in=self._built_in_translations(),
        )

    def _page(self, form, status=200):
        return render(
            self.request,
            "people/applications_form_text.html",
            {
                "tournament": self.tournament,
                "form": form,
                "heading": _("Introduction above the form")
                if self.row.key == INTRODUCTION
                else self.row.kind_label,
                "introduction": self.row.key == INTRODUCTION,
                "built_in": self.row.built_in,
                "changed": form.instance.pk is not None,
                "back_url": self.url(self.done),
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        return self._page(self._form(self.tournament))

    def _apply(self, request, tournament):
        form = self._form(tournament, request.POST)
        # Not ``form.instance``: checking the form puts the posted text into it.
        stored = tournament.form_texts.filter(key=self.row.key)
        if "reset" in request.POST and (form.instance.pk is None or not form.stale):
            stored.delete()
            messages.success(
                request,
                _("The form shows the built-in text again.")
                if self.row.built_in
                else _("Removed the introduction."),
            )
        elif form.is_valid():
            own_text = not content.same_text(form.instance.text, self.row.built_in)
            if not own_text and form.only_built_in():  # the built-in wording needs no row
                stored.delete()
            else:
                form.save()
            messages.success(request, _("Saved the text."))
        else:
            return self._page(form, status=form.invalid_status)
        return redirect(self.url(self.done))
