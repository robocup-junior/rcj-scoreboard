"""Calling votes, and standing as a candidate."""

from dataclasses import dataclass

from django import forms

from regional import board, electorate, leagues
from regional.ballot import service
from regional.bylaws import template as bylaws_template
from regional.models import Election, Option, Region

MOTION = "motion"

_HOW = {Election.Mode.SECRET: "by secret ballot", Election.Mode.OPEN: "by open vote"}


@dataclass(frozen=True)
class Row:
    """One line of the "Call votes" table: a vote that can be called, or why it cannot."""

    value: str
    label: str
    who: str
    mode: str
    #: Why the vote cannot be ticked; empty when it can.
    blocked: str = ""
    #: The vote of this kind that is under way, when that is what blocks it.
    running: Election | None = None

    @property
    def is_secret(self) -> bool:
        return self.mode == Election.Mode.SECRET


def _votes(count: int) -> str:
    return "1 vote" if count == 1 else f"{count} votes"


def _row(region: Region, settings: dict, kind: str, *, branch: str = "", league: str = "") -> Row:
    asked = Election(region=region, kind=kind, branch=branch, league=league)
    voters = len(electorate.slots(asked))
    blocked = ""
    if kind == Election.Kind.LEAGUE_REP:
        value, label = f"rep:{league}", f"{leagues.league_name(league)} representative"
        teams = "1 confirmed team" if voters == 1 else f"{voters} confirmed teams"
        who = f"{teams}, one vote each" if voters else "No confirmed team yet"
    else:
        name = leagues.BRANCH_NAMES[branch]
        value, label = f"chair:{branch}", f"{name} chair"
        who = f"The {name} board members" + (f", {_votes(voters)}" if voters else "")
        if not voters and branch == leagues.JUNIOR:
            blocked = "Can be called after the Junior representatives are elected."
        elif not voters:
            blocked = f"Can be called after the {name} board members are entered."
    running = (
        Election.objects.filter(region=region, kind=kind, branch=branch, league=league)
        .exclude(state=Election.State.CLOSED)
        .first()
    )
    if running:
        blocked = "This vote is under way."
    return Row(value, label, who, service.ballot_mode(settings, kind), blocked, running)


def callable_votes(region: Region) -> list[Row]:
    """What a manager can call at once: a representative for each Junior league, a chair for
    each branch, and a motion. Values are ``rep:<league>``, ``chair:<branch>`` and ``motion``."""
    settings, _version = bylaws_template.in_force(region)
    rows = [
        _row(region, settings, Election.Kind.LEAGUE_REP, branch=leagues.JUNIOR, league=key)
        for key in region.leagues
        if leagues.branch_of(key) == leagues.JUNIOR
    ]
    rows += [
        _row(region, settings, Election.Kind.CHAIR, branch=branch)
        for branch in board.branches(region)
    ]
    members = len(electorate.slots(Election(region=region, kind=Election.Kind.MOTION)))
    who = f"The whole board, {_votes(members)}" if members else "The whole board"
    rows.append(Row(MOTION, "A motion", who, service.ballot_mode(settings, Election.Kind.MOTION)))
    return rows


def how_votes_are_cast(region: Region) -> str:
    """What the bylaws in force say about secret and open votes, as a sentence or two."""
    settings, _version = bylaws_template.in_force(region)
    rep, chair, motion = (
        service.ballot_mode(settings, kind)
        for kind in (Election.Kind.LEAGUE_REP, Election.Kind.CHAIR, Election.Kind.MOTION)
    )
    if rep == chair:
        people = f"people are elected {_HOW[rep]}"
    else:
        people = (
            f"league representatives are elected {_HOW[rep]}, that chairs are elected {_HOW[chair]}"
        )
    text = f"The bylaws say that {people} and that motions are decided {_HOW[motion]}."
    if Election.Mode.OPEN in (rep, chair, motion):
        text += " In an open vote every vote is shown with the voter's name and written to the log."
    return text


class CallForm(forms.Form):
    """The votes to announce together; a motion also needs its title and text."""

    votes = forms.MultipleChoiceField(
        label="What is voted on", required=False, widget=forms.CheckboxSelectMultiple
    )
    title = forms.CharField(
        label="Title of the motion",
        max_length=200,
        required=False,
        help_text="What the board decides, in a few words.",
    )
    text = forms.CharField(
        label="Text of the motion",
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="The full wording the board votes Yes or No on.",
    )

    def __init__(self, *args, region: Region, **kwargs):
        super().__init__(*args, **kwargs)
        self.rows = callable_votes(region)
        self.fields["votes"].choices = [
            (row.value, row.label) for row in self.rows if not row.blocked
        ]

    def clean(self):
        data = super().clean()
        ticked = data.get("votes")
        if ticked is not None and not ticked:
            self.add_error("votes", "Tick what is to be voted on.")
        if MOTION in (ticked or ()):
            for name in ("title", "text"):
                if not data.get(name):
                    self.add_error(name, "A motion needs this.")
        return data

    def called(self) -> tuple[list[dict], dict | None]:
        """The cleaned choice: the elections as ``kind`` plus ``league`` or ``branch``, and the
        motion's ``title`` and ``text`` when one is ticked."""
        elections, motion = [], None
        for value in self.cleaned_data["votes"]:
            kind, _, key = value.partition(":")
            if kind == "rep":
                elections.append({"kind": Election.Kind.LEAGUE_REP, "league": key})
            elif kind == "chair":
                elections.append({"kind": Election.Kind.CHAIR, "branch": key})
            else:
                motion = {name: self.cleaned_data[name] for name in ("title", "text")}
        return elections, motion


class StandForm(forms.Form):
    statement = forms.CharField(
        label="Why you stand",
        required=False,
        max_length=Option._meta.get_field("statement").max_length,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Voters read it next to your name, picture and short bio.",
    )
