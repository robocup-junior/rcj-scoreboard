"""The draft of a region's bylaws: the settings, the board's own articles and the whole text."""

from django import forms
from django.db import IntegrityError, transaction

from core.concurrency import FORM_STALE, ModelForm
from core.web.widgets import PickList
from regional import leagues
from regional.bylaws import drafts, template
from regional.bylaws.clauses import squeezed
from regional.models import BylawsVersion

ALREADY_STARTED = "Somebody else started a draft just now. Reload the page to change theirs."
#: The one field for elections of people writes both stored settings.
ELECTION_BALLOTS = ("ballot_league_rep", "ballot_chair")

_YEARS = [(years, "1 year" if years == 1 else f"{years} years") for years in template.TERM_YEARS]


def _term(label: str) -> forms.TypedChoiceField:
    return forms.TypedChoiceField(
        label=label, choices=_YEARS, coerce=int, widget=PickList(single=True, label=label)
    )


def _choice(key: str, choices) -> forms.ChoiceField:
    label = template.FIELDS[key]
    return forms.ChoiceField(
        label=label, choices=choices, widget=PickList(single=True, label=label)
    )


def _text(key: str, **kwargs) -> forms.CharField:
    return forms.CharField(label=template.FIELDS[key], required=False, max_length=300, **kwargs)


class ItemForm(forms.Form):
    """One article of the board's own; emptying both boxes removes it."""

    title = forms.CharField(label="Title", required=False, max_length=200)
    text = forms.CharField(
        label="Text", required=False, max_length=5000, widget=forms.Textarea(attrs={"rows": 3})
    )

    def clean(self):
        cleaned = super().clean()
        if bool(cleaned.get("title")) != bool(cleaned.get("text")) and not self.errors:
            raise forms.ValidationError("An item needs a title and a text.")
        return cleaned


ItemFormSet = forms.formset_factory(ItemForm, extra=0)


class BylawsDraftForm(ModelForm):
    """The draft, saved any number of times; ``action`` says what the pressed button asks for:
    ``save``, ``generated`` (drop the hand-written text) or ``propose``."""

    #: The settings and items are not model fields of this form, but a save over somebody else's
    #: change to them must be refused like any other.
    token_extra_fields = ("settings", "items")

    official_name = _text(
        "official_name",
        help_text="Leave blank for “RoboCup Regional Committee” followed by the region's name.",
    )
    chair_term_years = _term(template.FIELDS["chair_term_years"])
    rep_term_years = _term(template.FIELDS["rep_term_years"])
    voting_members = _text("voting_members")
    casting_vote = forms.BooleanField(
        label="The chair has a casting vote",
        required=False,
        help_text=(
            "It applies to open votes only. A tie in a secret ballot on this site is reported "
            "as undecided and the vote is run again."
        ),
    )
    ballot_elections = _choice("ballot_elections", template.BALLOT_CHOICES)
    ballot_motion = _choice("ballot_motion", template.BALLOT_CHOICES)
    nomination = _text("nomination", widget=forms.Textarea(attrs={"rows": 2}))
    rules_published_at = _text("rules_published_at", help_text="A web address or a place.")
    qualification_published_at = _text(
        "qualification_published_at", help_text="A web address or a place."
    )
    complaints_contact = _text("complaints_contact", help_text="An email or postal address.")
    amendment_majority = _choice("amendment_majority", template.MAJORITY_CHOICES)
    custom_text = forms.CharField(
        label="Text of the bylaws",
        required=False,
        max_length=100_000,
        widget=forms.Textarea(attrs={"rows": 24}),
        help_text=(
            "This is the generated text. While you leave it as it is, the bylaws follow the "
            "settings and your items."
        ),
    )

    class Meta:
        model = BylawsVersion
        fields = ["custom_text", "reason"]
        widgets = {
            "reason": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {
            "reason": "Optional. The Board reads it on the motion before voting.",
        }

    def __init__(self, *args, region, user, **kwargs):
        self.region = region
        draft = drafts.draft_of(region) or drafts.new_draft(region, user)
        settings = {**template.DEFAULTS, **draft.settings}
        #: The text generated from the draft as the page shows it; the box starts from it.
        self.generated = template.render(region, settings, items=draft.items)
        kwargs["initial"] = {**settings, "ballot_elections": settings["ballot_league_rep"]}
        super().__init__(*args, instance=draft, **kwargs)
        self.initial["custom_text"] = draft.custom_text or self.generated
        self.initial["reason"] = draft.reason
        if not any(leagues.branch_of(key) == leagues.JUNIOR for key in region.leagues):
            del self.fields["qualification_published_at"]
        self.items = ItemFormSet(
            self.data if self.is_bound else None, prefix="items", initial=draft.items
        )
        self.action = self.data.get("action", "save")

    def clean(self):
        cleaned = super().clean()
        # A page that showed a draft which has since been proposed or discarded.
        if self.instance._state.adding and self.data.get("token"):
            raise forms.ValidationError(FORM_STALE, code="stale")
        if not self.items.is_valid():
            raise forms.ValidationError("Check your own items below.", code="items")
        if self.errors:
            return cleaned
        current = {**template.DEFAULTS, **self.instance.settings}
        settings = {key: cleaned.get(key, current[key]) for key in template.DEFAULTS}
        settings.update(dict.fromkeys(ELECTION_BALLOTS, cleaned["ballot_elections"]))
        items = [
            {"title": row["title"], "text": row["text"]}
            for row in self.items.cleaned_data
            if row.get("title")
        ]
        text = cleaned["custom_text"].replace("\r\n", "\n")
        # A box left as the page filled it, or holding what these settings generate, is not a
        # text written by hand: the bylaws keep following the settings.
        untouched = {"", squeezed(self.generated)}
        untouched.add(squeezed(template.render(self.region, settings, items=items)))
        if self.action == "generated" or squeezed(text) in untouched:
            text = ""
        self.instance.settings = settings
        self.instance.items = items
        self.instance.custom_text = cleaned["custom_text"] = text
        self.instance.changed_clauses = (
            template.changed_clauses(self.region, settings, text) if text else []
        )
        if self.action == "propose":
            refused = drafts.bar(self.instance)
            if refused:
                raise forms.ValidationError(refused[1], code=refused[0])
        return cleaned

    def required_clauses(self) -> list[dict]:
        """The clauses the Federation requires as the page lists them: each with its generated
        wording and whether the draft's hand-written text changes it."""
        draft = self.instance
        changed = set(draft.changed_clauses) if draft.custom_text else set()
        return [
            {"clause": clause, "wording": wording, "changed": clause.key in changed}
            for clause, wording in template.required_clauses(self.region, draft.settings)
        ]

    def save_draft(self) -> BylawsVersion | None:
        """Stores the draft; None (and a form error) when somebody else started one meanwhile."""
        draft = self.instance
        draft.text = template.render(self.region, draft.settings, items=draft.items)
        try:
            with transaction.atomic():
                draft.save()
        except IntegrityError:
            self.add_error(None, forms.ValidationError(ALREADY_STARTED, code="stale"))
            return None
        return draft
