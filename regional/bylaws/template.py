"""A region's bylaws as text, generated from a handful of settings.

The text follows the RoboCup Federation's Regional Committee Bylaw Template, Articles 1 to 12.
A region changes its bylaws only by changing the settings, and those only by a vote of its
board (``regional.models.BylawsVersion``); until the first vote the defaults here apply.
"""

import datetime

from regional import leagues
from regional.ballot.tally import SIMPLE, TWO_THIRDS
from regional.models import BylawsVersion, Region

MAJORITIES = {SIMPLE: "a simple majority", TWO_THIRDS: "a two-thirds majority"}
MAJORITY_CHOICES = [(SIMPLE, "Simple majority"), (TWO_THIRDS, "Two-thirds majority")]
TERM_YEARS = (1, 2, 3)

DEFAULTS = {
    "official_name": "",
    "chair_term_years": 3,
    "rep_term_years": 2,
    "casting_vote": False,
    "voting_members": "All Board members",
    "nomination": (
        "Any member of the region may stand; candidates nominate themselves before voting opens."
    ),
    "rules_published_at": "",
    "qualification_published_at": "",
    "complaints_contact": "",
    "amendment_majority": TWO_THIRDS,
}

#: What each setting is called on the pages, in the order of the articles that use it.
FIELDS = {
    "official_name": "Official name",
    "chair_term_years": "Term of a chair",
    "rep_term_years": "Term of a league representative",
    "voting_members": "Voting members",
    "casting_vote": "Casting vote of the chair",
    "nomination": "Nomination of candidates",
    "rules_published_at": "Where local rule adaptations are published",
    "qualification_published_at": "Where Junior qualification criteria and results are published",
    "complaints_contact": "Where complaints are sent",
    "amendment_majority": "Majority needed to amend the bylaws",
}

UNDECIDED = "[to be decided by the Board]"
NOT_ADOPTED = "Proposed; not yet adopted."


def in_force(region: Region) -> tuple[dict, BylawsVersion | None]:
    """The settings in force, and the adopted version they come from.

    The version is None while the region has adopted none and the Federation's defaults apply.
    """
    version = (
        BylawsVersion.objects.filter(region=region, state=BylawsVersion.State.ADOPTED)
        .order_by("-number")
        .first()
    )
    if version is None:
        return dict(DEFAULTS), None
    return {**DEFAULTS, **version.settings}, version


def _years(count: int) -> str:
    return "1 year" if count == 1 else f"{count} years"


def _day(value: datetime.date) -> str:
    return f"{value.day} {value:%B %Y}"


def _adoption(adopted_on: datetime.date | None) -> str:
    if adopted_on is None:
        return NOT_ADOPTED
    return (
        f"These bylaws were adopted on {_day(adopted_on)} by the Board, "
        "by electronic secret ballot."
    )


def _filled(region: Region, settings: dict) -> dict:
    """The settings with every blank replaced by what the text says in its place."""
    filled = {**DEFAULTS, **settings}
    filled["official_name"] = filled["official_name"] or f"RoboCup Regional Committee {region.name}"
    for key in ("voting_members", "nomination"):
        filled[key] = filled[key] or DEFAULTS[key]
    for key in ("rules_published_at", "qualification_published_at", "complaints_contact"):
        filled[key] = filled[key] or UNDECIDED
    return filled


def described(region: Region, settings: dict) -> list[tuple[str, str, str]]:
    """``(key, label, value in words)`` for every setting, in the order of ``FIELDS``."""
    filled = _filled(region, settings)
    words = {
        **filled,
        "chair_term_years": _years(filled["chair_term_years"]),
        "rep_term_years": _years(filled["rep_term_years"]),
        "casting_vote": "Yes" if filled["casting_vote"] else "No",
        "amendment_majority": dict(MAJORITY_CHOICES)[filled["amendment_majority"]],
    }
    return [(key, label, words[key]) for key, label in FIELDS.items()]


def changes(region: Region, old: dict, new: dict) -> list[str]:
    """One line per setting that differs: ``Label: old → new``."""
    before = described(region, old)
    after = described(region, new)
    return [
        f"{label}: {was} → {now}"
        for (_, label, was), (_, _, now) in zip(before, after, strict=True)
        if was != now
    ]


def _branches(region: Region) -> list[str]:
    found = {leagues.branch_of(key) for key in region.leagues}
    return [branch for branch in (leagues.MAJOR, leagues.JUNIOR) if branch in found]


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else f"{text}."


def render(region: Region, settings: dict, adopted_on: datetime.date | None = None) -> str:
    """The bylaws as plain text: a heading per article, its clauses numbered, blank lines between."""
    s = _filled(region, settings)
    branches = _branches(region)
    branch_names = [leagues.BRANCH_NAMES[branch] for branch in branches]
    countries = ", ".join(region.country_names) or UNDECIDED
    league_names = ", ".join(region.league_names) or UNDECIDED
    chair_term = _years(s["chair_term_years"])
    rep_term = _years(s["rep_term_years"])

    if len(branch_names) == 2:
        development = "the Major and Junior leagues"
        chairs = "one chair for the Major leagues and one chair for the Junior leagues"
    elif branch_names:
        development = f"the {branch_names[0]} leagues"
        chairs = f"one chair for the {branch_names[0]} leagues"
    else:
        development = "the Major and Junior leagues"
        chairs = "one chair for each branch (Major, Junior) the region takes part in"

    if s["casting_vote"]:
        casting = (
            "When a vote is tied, the chair has a casting vote. A tie in a secret electronic "
            "ballot is reported as undecided and the vote is run again, because a casting vote "
            "cannot be applied to a secret ballot."
        )
    else:
        casting = "The chair does not have a casting vote."

    articles: list[tuple[str, list[str]]] = [
        (
            "Name and status",
            [
                f"The name of the Regional Committee is {s['official_name']}.",
                "It is a Regional Committee under the authority of the RoboCup Federation.",
                f"Its scope is the following region: {countries}.",
            ],
        ),
        (
            "Purpose",
            [
                "The Regional Committee promotes RoboCup and its mission in the region.",
                "It coordinates the regional RoboCup activities.",
                "It upholds the standards, rules and branding of RoboCup.",
                f"It supports the development of {development} in the region.",
                "It acts in the best interest of the RoboCup community.",
            ],
        ),
        (
            "Structure",
            [
                "The Regional Committee is governed by a Board.",
                f"The Board consists of {chairs}, and one representative for each "
                f"participating league: {league_names}.",
                "League representatives are elected by the active teams of their league in "
                "the region and represent the interests of those teams in good faith.",
            ],
        ),
        (
            "Chairs",
            [
                "The chairs lead the Board, represent the Regional Committee externally, and "
                "ensure compliance with the RoboCup Federation's rules and reporting to it.",
                f"A chair serves a term of {chair_term} and at most two consecutive terms. "
                "After two consecutive terms the person may stand again one year after the "
                "second term ended.",
            ],
        ),
        (
            "Decision-making",
            [
                "Decisions are made in a transparent, documented and democratic way.",
                f"Voting members: {_sentence(s['voting_members'])}",
                "Each voting member has one vote. Decisions are taken by a simple majority of "
                f"the votes cast unless these bylaws say otherwise. {casting}",
                "The results of all votes are recorded and are available to the Board of "
                "Trustees of the RoboCup Federation on request.",
            ],
        ),
        (
            "Elections",
            [
                f"The chairs are elected at least every {chair_term}, the league "
                f"representatives every {rep_term}.",
                f"Nomination: {_sentence(s['nomination'])}",
                "Elections are held by secret ballot, cast electronically.",
            ],
        ),
        (
            "Events",
            [
                "The Regional Committee approves the regional RoboCup events.",
                "Regional events follow the RoboCup and RoboCupJunior rules, are non-profit or "
                "cost-recovering, and use the official branding.",
                "Local adaptations of the rules are documented in writing, published at "
                f"{s['rules_published_at']}, and announced before the competition.",
            ],
        ),
        (
            "Junior qualification",
            [
                "Qualification of Junior teams for international events is fair, inclusive, "
                "transparent, documented and non-profit.",
                "The qualification criteria and results are published at "
                f"{s['qualification_published_at']}.",
            ]
            if leagues.JUNIOR in branches
            # Kept as an article so that the numbering matches the Federation's template.
            else ["Not applicable: the region takes part in no Junior league."],
        ),
        (
            "Complaints",
            [
                "Any team, participant or stakeholder may file a complaint about governance, "
                "the organization of an event, or qualification.",
                f"Complaints are sent in writing to {s['complaints_contact']}. They are "
                "acknowledged within one month and handled by a complaints panel of the Board "
                "whose procedure is public.",
            ],
        ),
        (
            "Transparency",
            [
                "The Regional Committee keeps a website in English with its composition, its "
                "procedures and bylaws, the local rule adaptations, the qualification criteria, "
                "and its annual reports.",
                "Every year it publishes a report in English to the RoboCup Federation: its "
                "composition, the active teams, the events held, the participation in "
                "tournaments, a financial overview, and its plans.",
            ],
        ),
        (
            "Amendments",
            [
                "These bylaws are amended by a documented vote of the Board with "
                f"{MAJORITIES[s['amendment_majority']]} of the votes cast. The Board of "
                "Trustees of the RoboCup Federation is notified of every amendment.",
            ],
        ),
        ("Adoption", [_adoption(adopted_on)]),
    ]

    blocks = [f"Bylaws of {s['official_name']}"]
    for number, (heading, clauses) in enumerate(articles, start=1):
        blocks.append(f"Article {number}. {heading}")
        blocks += [f"{number}.{n} {clause}" for n, clause in enumerate(clauses, start=1)]
    return "\n\n".join(blocks) + "\n"


def text_in_force(version: BylawsVersion) -> str:
    """The text the board voted on, with the adoption article saying when it was adopted."""
    return version.text.replace(NOT_ADOPTED, _adoption(version.adopted_on))
