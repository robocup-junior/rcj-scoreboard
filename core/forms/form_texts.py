"""The texts of the volunteer form that organizers may put in their own words, and how the form
takes them over (glossary "Volunteer application").

A tournament stores only the texts it changed (``core.people.form_text_models.FormText``). Not
offered here: the privacy notice and the opt-in boxes (what people agreed to must stay readable
from the consent record), the age question (it names the tournament's first day) and the
qualifications, which have a page of their own.
"""

import re
from dataclasses import dataclass, replace

from django import forms
from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.concurrency import FORM_STALE, ModelForm
from core.forms.datetime import TournamentDateTimeField
from core.forms.referee_card import CARD_FIELDS
from core.forms.translations import TranslationsMixin
from core.forms.travel import TRAVEL_TIMES
from core.i18n import content
from core.people.form_text_models import FORM_TEXT_MAX, FormText

INTRODUCTION = "introduction"
NOTICE = "availability.notice"
TITLE, LABEL, HELP, NOTE = "title", "label", "help", "note"
#: What the organizers' pages call each kind (English like the rest of those pages).
KIND_LABELS = {
    TITLE: "Heading",  # not translated
    LABEL: "Question",  # not translated
    HELP: "Help text",  # not translated
    NOTE: "Note",  # not translated
}
#: The longest text of each kind; the others may be as long as a text can be.
SHORT = {TITLE: 120, LABEL: 300}

#: The cards of ``people/_application_cards.html`` in page order: name, title and the fields
#: whose label and help text can change. A card is listed while it has one of its fields.
CARDS = (
    ("your_email", _("Your e-mail address"), ("email",)),
    (
        "availability",
        _("When you can help"),
        ("availability_note", "travelling_with_team", "team_name", "staying_with_team"),
    ),
    ("tshirt", _("T-shirt"), ("tshirt_size",)),
    (
        "about_you",
        _("About you"),
        (
            "first_name",
            "last_name",
            "gender",
            "region",
            "english_proficiency",
            "languages",
            "past_tournaments",
            "dietary",
            "dietary_note",
            "other_limitations",
        ),
    ),
    ("roles", _("Roles you would like"), ("wish_roles",)),
    ("referee_card", _("Refereeing"), CARD_FIELDS),
    ("review_counts", _("Documents you can review"), ()),
    ("accommodation", _("Accommodation"), ("wants_bed", "bed_note")),
    ("travel_times", _("Arrival and departure"), TRAVEL_TIMES),
    (
        "registration",
        _("Registration and visa"),
        ("registration_support", "symposium_attending", "visa_letter"),
    ),
    ("anything_else", _("Anything else"), ("application_note",)),
    ("your_data", _("Your data"), ()),
)
#: The page shows no label for these: the card's title says it.
NO_LABEL = {"wish_roles"}


@dataclass(frozen=True)
class Row:
    """One text of the form: its wording now and the built-in one."""

    key: str
    kind: str
    built_in: str
    text: str
    changed: bool

    @property
    def kind_label(self) -> str:
        return KIND_LABELS[self.kind]

    def fixed(self) -> Row:
        """The same row with its texts in the language active now."""
        return replace(self, built_in=str(self.built_in), text=str(self.text))


@dataclass(frozen=True)
class Card:
    title: str
    rows: list[Row]


def apply_texts(form, tournament) -> None:
    """Give ``form`` the tournament's own texts, in the reader's language. Sets ``titles`` (the
    cards' titles), ``introduction`` and ``text_cards`` (every text organizers can change). Call
    once the form's fields are final."""
    own = {row.key: content.shown(row, "text", tournament) for row in tournament.form_texts.all()}
    if form.offer_only:
        # The help text there says that they join either way, which the own text can't know.
        own.pop("leagues.help", None)

    def row(key, kind, built_in):
        return Row(key, kind, built_in, own.get(key, built_in), key in own)

    form.introduction = own.get(INTRODUCTION, "")
    form.titles, form.text_cards = {}, []
    for name, title, fields in CARDS:
        head = row(f"card.{name}", TITLE, title)
        form.titles[name] = head.text
        rows = [head]
        if name == "availability" and form.takes_longer:
            notice = row(NOTICE, NOTE, form.takes_longer)
            form.takes_longer = notice.text
            rows.append(notice)
        present = [field for field in fields if field in form.fields]
        for field in present:
            rows += _apply_field(form.fields[field], field, row)
        shown = present or name == "your_data"
        if shown or (name == "review_counts" and form.review_documents):
            form.text_cards.append(Card(head.text, rows))


def _without_zone(text: str) -> str:
    """``text`` without the built-in line that names a zone
    (``core.forms.datetime.localize_datetime_fields``), in any language of the app: the first
    sentence that is this line. The same words within a sentence are the organizer's own."""
    for language, _name in settings.LANGUAGES:
        with translation.override(language):
            before, after = (gettext("Time zone: %(zone)s.") % {"zone": "\0"}).split("\0")
        line = re.escape(before) + r"[\w/+-]+" + re.escape(after) + r"\s*"
        text, dropped = re.subn(r"(^|[.!?]\s+|\n)" + line, r"\1", text, count=1)
        if dropped:
            break
    return text.strip()


def _apply_field(field, name, row) -> list[Row]:
    rows = []
    if name not in NO_LABEL:
        label = row(f"{name}.label", LABEL, field.label)
        if getattr(field.widget, "label", None) == field.label:
            field.widget.label = label.text  # what a screen reader calls a pick list
        field.label = label.text
        rows.append(label)
    if field.help_text:
        text = row(f"{name}.help", HELP, field.help_text)
        if isinstance(field, TournamentDateTimeField):
            # The built-in help of a time names its zone. An own text must not hide that, nor
            # name the zone the tournament, or the one it was copied from, had before.
            field.help_text = f"{field.help_text} {_without_zone(str(text.text))}".strip()
        else:
            field.help_text = text.text
        rows.append(text)
    return rows


class FormTextForm(TranslationsMixin, ModelForm):
    """One text and its translations. ``built_in`` has the app's own translations of the text by
    language: until the text is changed here for the first time each starts in its language's box,
    so that changing the main text alone leaves the others as they are. After that an empty box
    is one the organizer emptied, and stays empty."""

    # A text someone else changed first exists by now, and this page posts no token for it.
    token_required = True
    translated_fields = ("text",)

    class Meta:
        model = FormText
        fields = ("text",)

    def __init__(self, *args, kind, built_in, **kwargs):
        super().__init__(*args, **kwargs)
        self._built_in = built_in
        if kind in SHORT:
            widget = forms.TextInput(attrs={"class": "form-control"})
        else:
            rows = 8 if kind == INTRODUCTION else 3
            widget = forms.Textarea(attrs={"class": "form-control", "rows": rows})
        self.fields["text"] = FormText._meta.get_field("text").formfield(
            max_length=SHORT.get(kind, FORM_TEXT_MAX), widget=widget
        )
        self.add_translations(self.instance.tournament)
        if self.instance.pk is None:
            for language in self._languages:
                self.fields[f"tr_{language}_text"].initial = built_in.get(language, "")

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk is None and self.data.get(self.token_field):
            # Someone went back to the built-in text since this page was opened.
            raise forms.ValidationError(FORM_STALE, code="stale")
        return cleaned

    def merged_translations(self, obj=None):
        merged = super().merged_translations(obj)
        for language, text in self._built_in.items():
            stored = merged.get(language, {}).get("text")
            if stored and content.same_text(stored["text"], text):
                # The app's own translation fits whatever the main text says now.
                stored["source"] = self.instance.text
        return merged

    def only_built_in(self) -> bool:
        """Whether no translation differs from the app's own one; one the organizer emptied does."""
        merged = self.merged_translations()
        return all(
            content.same_text(
                merged[language]["text"]["text"] if language in merged else "",
                self._built_in.get(language, ""),
            )
            for language in {*merged, *self._built_in}
        )
