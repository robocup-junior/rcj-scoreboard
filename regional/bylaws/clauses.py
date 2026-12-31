"""The clauses of the bylaws that the RoboCup Federation requires, and whether a text that a
board wrote by hand still contains them.

Each clause is named once here: where it stands in the generated text
(``regional.bylaws.template.articles``) and what it stands for. The Federation's Regional
Committee Procedures were not at hand when this list was written, so ``stands_for`` words what
the generated clause itself says, and the list holds the clauses of the generated text that no
setting of the region can change in substance.

A hand-written text keeps a clause when it contains the clause's generated wording. Both are
compared with every run of whitespace read as one space, and without the clause's number, so
breaking lines differently, renumbering, moving a clause or adding sentences elsewhere changes
nothing. Any other difference inside the clause counts as a change, and so does leaving it out.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Clause:
    key: str
    #: The place in the generated text: the article and the clause in it, both counted from 1.
    article: int
    clause: int
    #: What the clause stands for, as the rest of a sentence that starts "Article 4.2: ".
    stands_for: str
    #: Only in the bylaws of a region that takes part in a Junior league.
    junior: bool = False

    @property
    def place(self) -> str:
        return f"Article {self.article}.{self.clause}"


REQUIRED = (
    Clause(
        "authority",
        1,
        2,
        "the Regional Committee stands under the authority of the RoboCup Federation.",
    ),
    Clause(
        "standards",
        2,
        3,
        "the Regional Committee upholds the standards, rules and branding of RoboCup.",
    ),
    Clause(
        "board",
        3,
        2,
        "the Board has one chair for each branch and one representative for each participating "
        "league.",
    ),
    Clause(
        "league_representatives",
        3,
        3,
        "league representatives are elected by the active teams of their league in the region.",
    ),
    Clause(
        "chair_term",
        4,
        2,
        "the Federation's procedures allow a term of at most three years for a chair, and one "
        "re-election followed by a break.",
    ),
    Clause(
        "decisions", 5, 1, "decisions are made in a transparent, documented and democratic way."
    ),
    Clause(
        "results",
        5,
        5,
        "the results of all votes are recorded and are available to the Board of Trustees of the "
        "RoboCup Federation on request.",
    ),
    Clause(
        "election_cycle",
        6,
        1,
        "chairs and league representatives are elected again at the end of every term.",
    ),
    Clause(
        "events",
        7,
        2,
        "regional events follow the RoboCup and RoboCupJunior rules, make no profit and use the "
        "official branding.",
    ),
    Clause(
        "rule_adaptations",
        7,
        3,
        "local adaptations of the rules are written down, published and announced before the "
        "competition.",
    ),
    Clause(
        "qualification",
        8,
        1,
        "the qualification of Junior teams for international events is fair, inclusive, "
        "transparent, documented and non-profit.",
        junior=True,
    ),
    Clause(
        "qualification_published",
        8,
        2,
        "the qualification criteria and results are published.",
        junior=True,
    ),
    Clause(
        "complaints",
        9,
        1,
        "any team, participant or stakeholder may file a complaint about governance, an event "
        "or qualification.",
    ),
    Clause(
        "complaints_handling",
        9,
        2,
        "complaints are acknowledged within one month and handled by a panel whose procedure is "
        "public.",
    ),
    Clause(
        "website",
        10,
        1,
        "the Regional Committee keeps a website in English with its composition, procedures, "
        "bylaws, rule adaptations, qualification criteria and annual reports.",
    ),
    Clause(
        "annual_report",
        10,
        2,
        "the Regional Committee reports to the RoboCup Federation in English every year.",
    ),
    Clause(
        "amendments",
        11,
        1,
        "the bylaws are amended by a documented vote of the Board, and the Board of Trustees of "
        "the RoboCup Federation is told of every amendment.",
    ),
)
BY_KEY = {clause.key: clause for clause in REQUIRED}


def squeezed(text: str) -> str:
    """The text with every run of whitespace as one space."""
    return " ".join(text.split())


def generated(articles: list[tuple[str, list[str]]], junior: bool) -> list[tuple[Clause, str]]:
    """Each required clause with its wording in the generated ``articles``; ``junior`` says
    whether the region takes part in a Junior league."""
    return [
        (clause, articles[clause.article - 1][1][clause.clause - 1])
        for clause in REQUIRED
        if junior or not clause.junior
    ]


def changed(required: list[tuple[Clause, str]], text: str) -> list[str]:
    """The keys of the ``required`` clauses whose generated wording ``text`` does not contain."""
    written = squeezed(text)
    return [clause.key for clause, wording in required if squeezed(wording) not in written]
