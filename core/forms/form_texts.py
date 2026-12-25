"""The texts of the volunteer form that organizers may put in their own words, and how the form
takes them over (glossary "Volunteer form").

A tournament stores only the texts it changed (``core.people.form_text_models.FormText``). Not
offered here: the privacy notice and the opt-in boxes (what people agreed to must stay readable
from the consent record), the age question (it names the tournament's first day) and the
qualifications, which have a page of their own.
"""

from dataclasses import dataclass, replace

from django import forms
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.forms.translations import TranslationsMixin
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
    (
        "referee_card",
        _("Refereeing"),
        (
            "leagues",
            "wanted_leagues",
            "organizations",
            "home_region",
            "other_regions",
            "conflict_teams",
            "conflict_note",
        ),
    ),
    ("review_counts", _("Documents you can review"), ()),
    ("accommodation", _("Accommodation"), ("wants_bed", "bed_note")),
    (
        "travel_times",
        _("Arrival and departure"),
        ("arrival_at", "arrival_unknown", "departure_at", "departure_unknown"),
    ),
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
        field.help_text = text.text
        rows.append(text)
    return rows


class FormTextForm(TranslationsMixin, ModelForm):
    """One text and its translations. The built-in wording again: ``FormTextView`` deletes the
    row."""

    # A text someone else changed first exists by now, and this page posts no token for it.
    token_required = True
    translated_fields = ("text",)

    class Meta:
        model = FormText
        fields = ("text",)

    def __init__(self, *args, kind, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["text"]
        if kind in SHORT:
            field.max_length = SHORT[kind]
            field.widget = forms.TextInput(attrs={"class": "form-control"})
        else:
            field.max_length = FORM_TEXT_MAX
            field.widget = forms.Textarea(
                attrs={"class": "form-control", "rows": 8 if kind == INTRODUCTION else 3}
            )
        field.validators = [forms.fields.validators.MaxLengthValidator(field.max_length)]
        field.widget.attrs["maxlength"] = field.max_length
        self.add_translations(self.instance.tournament)
