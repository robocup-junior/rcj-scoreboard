"""The clauses of the bylaws that the RoboCup Federation requires, and whether a text that a
board wrote by hand still contains them.

Each clause is named once here: where it stands in the generated text
(``regional.bylaws.template.articles``) and what it stands for: the requirement in the
Federation's procedures "RoboCup Regional Committees", version 1.2 of 19 June 2026, that the
board goes against when it takes the clause back. A generated clause can say more than the
procedures ask; ``stands_for`` says only what they ask. Clauses without such a requirement are
not listed.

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
        "only the Board of Trustees of the RoboCup Federation accredits a Regional Committee, "
        "and it can take the accreditation back.",
    ),
    Clause("promotion", 2, 1, "the Regional Committee promotes RoboCup in its region."),
    Clause(
        "standards",
        2,
        3,
        "the Regional Committee maintains the standards of RoboCup, adopts its international "
        "rules and uses its name and logos as the brand guidelines say.",
    ),
    Clause(
        "board",
        3,
        2,
        "the Board has at least one member for each league with active teams, and one chair each "
        "for Junior and Major when the region has both.",
    ),
    Clause(
        "league_representatives",
        3,
        3,
        "democratic processes ensure that the league representatives still represent the teams "
        "of their league in the region.",
    ),
    Clause("chair_contact", 4, 1, "the chair is the main contact for the RoboCup Federation."),
    Clause(
        "chair_term",
        4,
        2,
        "a chair serves a term of at most three years, can be re-elected once, and then steps "
        "down for at least one year.",
    ),
    Clause(
        "decisions",
        5,
        1,
        "all major decisions are made by transparent, well-documented democratic votes.",
    ),
    Clause(
        "election_cycle",
        6,
        1,
        "the chair is elected at least every three years.",
    ),
    Clause(
        "events",
        7,
        2,
        "no event under the RoboCup name is organized to make a profit, and events follow the "
        "international rules and the brand guidelines.",
    ),
    Clause(
        "rule_adaptations",
        7,
        3,
        "local adaptations of the rules are documented, publicly accessible and announced to the "
        "teams before the competition.",
    ),
    Clause(
        "qualification",
        8,
        1,
        "the qualification of Junior teams is open to all students of the region, has a clear "
        "process and makes no profit.",
        junior=True,
    ),
    Clause(
        "qualification_published",
        8,
        2,
        "the results of the Junior qualification are publicly accessible.",
        junior=True,
    ),
    Clause(
        "complaints",
        9,
        1,
        "there is a procedure for complaints about events under the RoboCup name and, with "
        "Junior teams, about qualification results.",
    ),
    Clause(
        "complaints_handling",
        9,
        2,
        "the procedure for complaints has a timeline.",
    ),
    Clause(
        "website",
        10,
        1,
        "the Regional Committee keeps a website in English that describes the RoboCup activities "
        "in the region.",
    ),
    Clause(
        "annual_report",
        10,
        2,
        "the Regional Committee publishes a report in English every year, with its composition, "
        "active teams, events, tournaments, finances and plans.",
    ),
    Clause(
        "amendments",
        11,
        1,
        "the bylaws are amended by a documented democratic vote, and the Board of Trustees of "
        "the RoboCup Federation always has the current version.",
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
