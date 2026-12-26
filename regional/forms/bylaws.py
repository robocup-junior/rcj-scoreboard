"""Proposing a change to a region's bylaws: the settings, and the motion that decides them."""

from django import forms
from django.db import IntegrityError, transaction

from core.web.widgets import PickList
from regional import leagues
from regional.ballot import service
from regional.bylaws import template
from regional.models import BylawsVersion, Election

OPEN_PROPOSAL = (
    "Another change to the bylaws is still waiting for the Board's vote. "
    "Propose yours once that motion is closed."
)
NOTHING_CHANGES = "Nothing changes compared with the bylaws in force."

_YEARS = [(years, "1 year" if years == 1 else f"{years} years") for years in template.TERM_YEARS]


def _term(label: str) -> forms.TypedChoiceField:
    return forms.TypedChoiceField(
        label=label, choices=_YEARS, coerce=int, widget=PickList(single=True, label=label)
    )


def _text(key: str, **kwargs) -> forms.CharField:
    return forms.CharField(label=template.FIELDS[key], required=False, max_length=300, **kwargs)


class BylawsProposalForm(forms.Form):
    """The settings of the bylaws, prefilled with those in force, and why they should change."""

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
    nomination = _text("nomination", widget=forms.Textarea(attrs={"rows": 2}))
    rules_published_at = _text("rules_published_at", help_text="A web address or a place.")
    qualification_published_at = _text(
        "qualification_published_at", help_text="A web address or a place."
    )
    complaints_contact = _text("complaints_contact", help_text="An email or postal address.")
    amendment_majority = forms.ChoiceField(
        label=template.FIELDS["amendment_majority"],
        choices=template.MAJORITY_CHOICES,
        widget=PickList(single=True, label=template.FIELDS["amendment_majority"]),
    )
    reason = forms.CharField(
        label="Reason for the change",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional. The Board reads it on the motion before voting.",
    )

    def __init__(self, *args, region, **kwargs):
        self.region = region
        self.current, _ = template.in_force(region)
        kwargs["initial"] = {**self.current, **kwargs.get("initial", {})}
        super().__init__(*args, **kwargs)
        if not any(leagues.branch_of(key) == leagues.JUNIOR for key in region.leagues):
            del self.fields["qualification_published_at"]

    def _open_proposal(self) -> bool:
        return BylawsVersion.objects.filter(
            region=self.region, state=BylawsVersion.State.PROPOSED
        ).exists()

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        if self._open_proposal():
            raise forms.ValidationError(OPEN_PROPOSAL, code="open")
        self.proposed = {key: cleaned.get(key, self.current[key]) for key in template.DEFAULTS}
        self.changes = template.changes(self.region, self.current, self.proposed)
        if not self.changes:
            raise forms.ValidationError(NOTHING_CHANGES, code="unchanged")
        return cleaned

    def motion_text(self) -> str:
        lines = [f"- {change}" for change in self.changes]
        parts = [self.cleaned_data["reason"], "What changes:\n" + "\n".join(lines)]
        return "\n\n".join(part for part in parts if part)

    def save(self, user) -> Election | None:
        """Stores the proposed version and returns its motion; None (and a form error) when somebody
        else proposed a change in the same moment."""
        last = self.region.bylaws.order_by("-number").values_list("number", flat=True).first()
        number = (last or 0) + 1
        with transaction.atomic():
            try:
                with transaction.atomic():
                    version = BylawsVersion.objects.create(
                        region=self.region,
                        number=number,
                        settings=self.proposed,
                        text=template.render(self.region, self.proposed),
                        proposed_by=user,
                    )
            except IntegrityError:
                # Two proposals at once take the same number; the second one is refused.
                self.add_error(None, forms.ValidationError(OPEN_PROPOSAL, code="open"))
                return None
            return service.call_motion(
                self.region,
                title=f"Adopt bylaws version {number}",
                text=self.motion_text(),
                user=user,
                bylaws=version,
            )
