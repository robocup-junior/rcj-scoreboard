"""A region's bylaws as text, generated from a handful of settings.

The text follows the RoboCup Federation's Regional Committee Bylaw Template, Articles 1 to 12.
A region changes its bylaws only by changing the settings, and those only by a vote of its
board (``regional.models.BylawsVersion``); until the first vote the defaults here apply.
"""

import datetime
from dataclasses import dataclass

from regional import leagues
from regional.ballot.tally import SIMPLE, TWO_THIRDS
from regional.bylaws import clauses
from regional.models import BylawsVersion, Region
from regional.rules import defaults as rule_defaults
from regional.rules import federation
from regional.rules.sentences import sentence as rule_sentence

MAJORITIES = {SIMPLE: "a simple majority", TWO_THIRDS: "a two-thirds majority"}
MAJORITY_CHOICES = [(SIMPLE, "Simple majority"), (TWO_THIRDS, "Two-thirds majority")]
TERM_YEARS = (1, 2, 3)
#: How a vote is cast; the values of ``Election.Mode``.
BALLOT_CHOICES = [("secret", "Secret ballot"), ("open", "Open vote")]
_CAST = {"secret": "secret ballot", "open": "open vote"}
#: The articles generated from the settings; the board's own are numbered on after them.
GENERATED_ARTICLES = 12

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
    "ballot_league_rep": "secret",
    "ballot_chair": "secret",
    "ballot_motion": "secret",
}

#: What each setting is called on the pages, in the order of the articles that use it.
#: ``ballot_elections`` stands for ``ballot_league_rep`` and ``ballot_chair``, which the pages
#: set together.
FIELDS = {
    "official_name": "Official name",
    "chair_term_years": "Term of a chair",
    "rep_term_years": "Term of a league representative",
    "voting_members": "Voting members",
    "casting_vote": "Casting vote of the chair",
    "ballot_motion": "Motions are decided by",
    "nomination": "Nomination of candidates",
    "ballot_elections": "Elections of people are decided by",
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


def _adoption(adopted_on: datetime.date | None, ballot: str = "secret") -> str:
    if adopted_on is None:
        return NOT_ADOPTED
    return (
        f"These bylaws were adopted on {_day(adopted_on)} by the Board, "
        f"by electronic {_CAST[ballot]}."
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
    ballots = dict(BALLOT_CHOICES)
    words = {
        **filled,
        "ballot_motion": ballots[filled["ballot_motion"]],
        "ballot_elections": ballots[filled["ballot_league_rep"]],
        "chair_term_years": _years(filled["chair_term_years"]),
        "rep_term_years": _years(filled["rep_term_years"]),
        "casting_vote": "Yes" if filled["casting_vote"] else "No",
        "amendment_majority": dict(MAJORITY_CHOICES)[filled["amendment_majority"]],
    }
    return [(key, label, words[key]) for key, label in FIELDS.items()]


def _article_changes(old: list[dict], new: list[dict]) -> list[str]:
    """One line per title of the board's own articles that was added, removed or changed."""
    before: dict[str, list[str]] = {}
    after: dict[str, list[str]] = {}
    for items, found in ((old, before), (new, after)):
        for item in items:
            found.setdefault(item["title"], []).append(item["text"])
    lines = []
    for title in {**before, **after}:
        if title not in before:
            lines.append(f"Article added: {title}")
        elif title not in after:
            lines.append(f"Article removed: {title}")
        elif before[title] != after[title]:
            lines.append(f"Article changed: {title}")
    return lines


def changes(region: Region, old: BylawsVersion | None, new: BylawsVersion) -> list[str]:
    """One line per difference between two versions; ``old`` None stands for the defaults."""
    old = old or BylawsVersion(settings={})
    before = described(region, old.settings)
    after = described(region, new.settings)
    lines = [
        f"{label}: {was} → {now}"
        for (_, label, was), (_, _, now) in zip(before, after, strict=True)
        if was != now
    ]
    lines += _article_changes(old.items, new.items)
    for change in rule_changes(old.rules, new.rules):
        title = f"{change.rule.title[0].lower()}{change.rule.title[1:]}"
        # Boxes that do not lead to the result change the graph and not what the rule says.
        said = (
            f"{change.was} → {change.now}"
            if change.was != change.now
            else f"the graph changed, and the rule still says: {change.now}"
        )
        lines.append(f"Election rule changed, {title}: {said}")
    if old.custom_text != new.custom_text:
        lines.append("The whole text changed")
    return lines


@dataclass(frozen=True)
class RuleChange:
    rule: rule_defaults.Rule
    #: The rule as a sentence, before and after.
    was: str
    now: str


def rule_changes(old_rules, new_rules) -> list[RuleChange]:
    """The election rules that differ between two versions' ``rules``, each with its old and
    its new sentence. Where the boxes of a graph are drawn is no difference."""
    return [
        RuleChange(
            rule,
            rule_sentence(rule.key, rule_defaults.graph_of(old_rules, rule.key)),
            rule_sentence(rule.key, rule_defaults.graph_of(new_rules, rule.key)),
        )
        for rule in rule_defaults.RULES
        if not rule_defaults.same(rule.key, old_rules, new_rules)
    ]


def _branches(region: Region) -> list[str]:
    found = {leagues.branch_of(key) for key in region.leagues}
    return [branch for branch in (leagues.MAJOR, leagues.JUNIOR) if branch in found]


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else f"{text}."


def articles(
    region: Region, settings: dict, adopted_on: datetime.date | None = None
) -> list[tuple[str, list[str]]]:
    """The generated articles in order, each as its heading and its clauses."""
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

    return [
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
                f"Motions are decided by {_CAST[s['ballot_motion']]}, cast electronically.",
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
                f"Elections are held by {_CAST[s['ballot_league_rep']]}, cast electronically.",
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


def render(
    region: Region,
    settings: dict,
    adopted_on: datetime.date | None = None,
    items: list[dict] | tuple = (),
) -> str:
    """The bylaws as plain text: a heading per article, its clauses numbered, blank lines between.
    The board's own ``items`` follow the generated articles, each as an article of its own."""
    generated = articles(region, settings, adopted_on)
    blocks = [f"Bylaws of {_filled(region, settings)['official_name']}"]
    for number, (heading, sentences) in enumerate(generated, start=1):
        blocks.append(f"Article {number}. {heading}")
        blocks += [f"{number}.{n} {sentence}" for n, sentence in enumerate(sentences, start=1)]
    for number, item in enumerate(items, start=len(generated) + 1):
        blocks += [f"Article {number}. {item['title']}", item["text"]]
    return "\n\n".join(blocks) + "\n"


def required_clauses(region: Region, settings: dict) -> list[tuple[clauses.Clause, str]]:
    """The clauses the Federation requires, each with its wording for these settings."""
    return clauses.generated(articles(region, settings), leagues.JUNIOR in _branches(region))


def changed_clauses(region: Region, settings: dict, text: str) -> list[str]:
    """The keys of the required clauses that the hand-written ``text`` leaves out or words
    differently from the text generated for these settings."""
    return clauses.changed(required_clauses(region, settings), text)


def against_requirements(region: Region, version: BylawsVersion) -> list[str]:
    """What ``BylawsVersion.changed_clauses`` holds for a version as it is now: the required
    clauses its hand-written text changes, then the Federation's requirements that its
    election rules do not meet (``regional.rules.federation``)."""
    text = version.custom_text
    written = changed_clauses(region, version.settings, text) if text else []
    return [*written, *federation.failed(version.rules)]


def text_in_force(version: BylawsVersion) -> str:
    """The text the board voted on, its own where it wrote one, with the adoption article
    saying when and how it was adopted."""
    motion = getattr(version, "motion", None)
    adoption = _adoption(version.adopted_on, motion.ballot if motion else "secret")
    return version.proposed_text.replace(NOT_ADOPTED, adoption)
