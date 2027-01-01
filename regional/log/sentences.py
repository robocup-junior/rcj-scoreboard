"""One entry of the audit log as a sentence of a region's or an institution's log page.

Nothing is written twice for this: the sentence is read from what the entry holds anyway,
its model, its action, the fields it changed and the few markers the services add (the
voters fixed at an opening, the count at a closing, what an overruling overruled, the
letter as signed). ``Reader`` says what the person looking may be told; every sentence asks
it for a person's name and for an invited address, and gets no more than that person may
see.
"""

import datetime
import json
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.utils.text import get_text_list

from regional import leagues
from regional.bylaws import clauses
from regional.models import (
    BylawsVersion,
    Election,
    Endorsement,
    Institution,
    InstitutionAdmin,
    Invitation,
    Member,
    OpenVote,
    Option,
    Region,
    RollEntry,
    Seat,
    StandInTeam,
)
from regional.rules import federation

CREATE, UPDATE, DELETE = LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE
#: How auditlog writes an empty value.
NONE = "None"
#: Fields that change with every save and say nothing.
_SILENT = frozenset({"updated_at", "created_at"})
SOMEBODY = "somebody"
A_PERSON = "a person"


@dataclass(frozen=True)
class Letter:
    """A letter of intent as it was signed."""

    leagues: list[str]
    resources: str
    roadmap: str
    signed_name: str


@dataclass(frozen=True)
class Line:
    """One row of a log page."""

    when: datetime.datetime
    who: str
    text: str
    #: A few small words after the sentence ("Open vote."); empty for most.
    note: str = ""
    #: The whole letter, on the entry of a signing and only for who may read it.
    letter: Letter | None = None
    #: The number of the entry, for the page to tell its rows apart.
    entry: int = 0


@dataclass
class Reader:
    """What the person looking at a log may be told, and the rows the sentences look up."""

    #: Site admins read e-mail addresses; everybody else reads names.
    emails: bool
    #: Kinds of invitation whose address this person reads (``Invitation.Kind`` values).
    invited: frozenset
    #: Whether a signing shows the letter and what changed in it.
    letters: bool
    #: The region's log says which institution a line is about; its own log need not.
    name_institutions: bool
    users: dict = field(default_factory=dict)
    invitations: dict = field(default_factory=dict)

    def person(self, user_id) -> str:
        user = self.users.get(_int(user_id))
        if user is None:
            return SOMEBODY
        name = user.get_full_name()
        if name:
            return name
        return user.email if self.emails else user.email.partition("@")[0]

    def who(self, entry: LogEntry) -> str:
        if entry.actor_id:
            return self.person(entry.actor_id)
        if not entry.actor_email:
            return "The scoreboard"
        return entry.actor_email if self.emails else "An account that was deleted"

    def invitee(self, entry: LogEntry) -> str:
        """The address an invitation went to, for who may read it. The log itself holds no
        address (it is masked there): it is read from the invitation while that exists."""
        invitation = self.invitations.get(_int(entry.object_pk))
        if invitation is None or invitation.kind not in self.invited:
            return A_PERSON
        return invitation.email


def _int(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


class _Entry:
    """An entry with its changes at hand."""

    def __init__(self, entry: LogEntry, reader: Reader):
        self.entry = entry
        self.reader = reader
        self.action = entry.action
        changes = entry.changes_dict
        self.changes = changes if isinstance(changes, dict) else {}
        data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
        self.data = data
        about = data.get("about")
        self.about = about if isinstance(about, dict) else {}
        self.name = entry.object_repr

    def new(self, name: str) -> str | None:
        """The value ``name`` got, or None when the entry did not change it to something."""
        pair = self.changes.get(name)
        if not isinstance(pair, list) or len(pair) != 2 or pair[1] in (NONE, ""):
            return None
        return pair[1]

    def old(self, name: str) -> str | None:
        pair = self.changes.get(name)
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] in (NONE, ""):
            return None
        return pair[0]

    def value(self, name: str) -> str | None:
        """The field as the row had it after the entry (before it, for a delete)."""
        if name in self.changes:
            return self.old(name) if self.action == DELETE else self.new(name)
        unchanged = self.data.get("unchanged")
        found = unchanged.get(name) if isinstance(unchanged, dict) else None
        return None if found in (None, NONE, "") else found

    def by(self, user_id) -> bool:
        """Whether the entry's actor is this account: the person did it themselves."""
        return self.entry.actor_id is not None and self.entry.actor_id == _int(user_id)

    def institution(self, lead: str = " ") -> str:
        """The institution's name after ``lead`` where the page has to say it, else nothing."""
        if not self.reader.name_institutions:
            return ""
        name = self.about.get("institution") or (
            self.name if self.entry.content_type.model_class() is Institution else ""
        )
        return f"{lead}{name}" if name else ""

    @property
    def election(self) -> str:
        return f"“{self.about.get('election') or self.name}”"

    def labels(self, model) -> str:
        """The names of the fields the entry changed, as the forms call them."""
        names = [name for name in self.changes if name not in _SILENT]
        found = []
        for name in names:
            try:
                found.append(str(model._meta.get_field(name).verbose_name))
            except LookupError, AttributeError:
                found.append(name.replace("_", " "))
        return get_text_list(found, "and")


def _date(value: str | None) -> str:
    try:
        return f"{datetime.date.fromisoformat((value or '')[:10]):%-d %B %Y}"
    except ValueError:
        return ""


def _json(value):
    try:
        return json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None


def _quoted(value: str) -> str:
    return f"“{value.strip()}”"


# ---- the region and its people ------------------------------------------------------------


def _region(e: _Entry):
    if e.action == CREATE:
        if e.new("added_with_committee") == "True":
            return "Added the region with the committee it already has."
        return "Started the region."
    if e.action == DELETE:
        return "Removed the region."
    state = e.new("state")
    if state == Region.State.CHECKED:
        reason = e.value("check_overruled")
        if reason:
            missing = e.data.get("missing")
            what = (
                f", overruling {get_text_list([_quoted(item) for item in missing], 'and')}"
                if isinstance(missing, list) and missing
                else ", overruling the check"
            )
            return f"Marked the region as checked{what}: {_quoted(reason)}"
        return "Marked the region as checked."
    if state == Region.State.DECLINED:
        note = e.value("review_note")
        return f"Declined the region: {_quoted(note)}" if note else "Declined the region."
    if state == Region.State.ACCREDITED:
        day = _date(e.value("accredited_on"))
        return "Marked the region as accredited by the Federation" + (f" on {day}." if day else ".")
    if state == Region.State.FOUNDING:
        return "Set the region back to being founded."
    changed = e.labels(Region)
    return f"Changed the region: {changed}." if changed else None


def _member(e: _Entry):
    user_id = e.about.get("user_id")
    name, own = e.reader.person(user_id), e.by(user_id)
    founder = e.value("founder")
    if e.action == CREATE:
        if founder == Member.Founder.YES:
            return "Became a founder." if own else f"Made {name} a founder."
        if founder == Member.Founder.ASKED:
            return "Asked to join the founders."
        return "Took a part in the region." if own else f"Gave {name} a part in the region."
    if e.action == DELETE:
        return "Left the region." if own else f"Removed {name} from the region."
    if "founder" in e.changes:
        if founder == Member.Founder.YES:
            return f"Accepted {name} as a founder."
        if founder == Member.Founder.ASKED:
            return "Asked to join the founders."
        return f"{name} is no longer a founder."
    if "contact_public" in e.changes:
        if e.new("contact_public") == "True":
            return "Chose to show their contact line on the region's public page."
        return "Chose not to show their contact line on the region's public page."
    return None


def _seat(e: _Entry):
    user_id, title = e.about.get("user_id"), e.about.get("title", "a seat")
    name = e.reader.person(user_id)
    if e.action == CREATE:
        if e.new("election"):
            return f"{name} was elected and took the seat: {title}."
        if e.by(user_id):
            return f"Accepted a seat on the board: {title}. Entered by hand."
        return f"Entered {name} on the board by hand: {title}."
    if e.action == DELETE:
        return f"Removed the term of {name} as {title} before it started."
    if e.new("left_on"):
        return f"Ended the term of {name} as {title}."
    changed = e.labels(Seat)
    return f"Changed the seat of {name} ({title}): {changed}." if changed else None


# ---- institutions, teams and invitations --------------------------------------------------


def _institution(e: _Entry):
    named = e.institution()
    if e.action == CREATE:
        return f"Registered the institution{named}."
    if e.action == DELETE:
        return f"Removed the institution{named}."
    if "letter_signed_at" in e.changes and e.new("letter_signed_at"):
        return _signing(e)
    if e.new("letter_scan"):
        return f"Uploaded a scan of the signed letter of intent{e.institution(' of ')}."
    if e.new("confirmed_at"):
        return f"Confirmed the institution{named}."
    changed = e.labels(Institution)
    return f"Changed the institution{named}: {changed}." if changed else None


def _signing(e: _Entry):
    again = e.old("letter_signed_at") is not None
    text = "Signed the letter of intent" + e.institution(" of ") + (" again." if again else ".")
    stored = e.data.get("letter")
    if not e.reader.letters or not isinstance(stored, dict):
        return text
    if again and "letter_leagues" in e.changes:
        before, after = (
            ", ".join(leagues.league_name(key) for key in _json(value) or [])
            for value in e.changes["letter_leagues"]
        )
        text += f" Leagues changed from {_quoted(before)} to {_quoted(after)}."
    letter = Letter(
        leagues=list(stored.get("leagues") or []),
        resources=stored.get("resources", ""),
        roadmap=stored.get("roadmap", ""),
        signed_name=stored.get("signed_name", ""),
    )
    return text, "", letter


def _institution_admin(e: _Entry):
    user_id = e.about.get("user_id")
    name, own = e.reader.person(user_id), e.by(user_id)
    state = e.value("state")
    yes, asked = InstitutionAdmin.State.YES, InstitutionAdmin.State.ASKED
    if e.action == CREATE:
        if state == asked:
            return f"Asked to act for the institution{e.institution()}."
        if own:
            return f"Became institution admin{e.institution(' of ')}."
        return f"Added {name} as institution admin{e.institution(' of ')}."
    if e.action == DELETE:
        if state == asked:
            if own:
                return f"Took back the request to act for the institution{e.institution()}."
            return f"Declined the request of {name} to act for the institution{e.institution()}."
        if own:
            return f"Stepped down as institution admin{e.institution(' of ')}."
        return f"Removed {name} as institution admin{e.institution(' of ')}."
    if e.new("state") == yes:
        if own:
            return f"Became institution admin{e.institution(' of ')}."
        return f"Accepted the request of {name} to act for the institution{e.institution()}."
    return None


def _team(e: _Entry):
    at = e.institution(" at ")
    if e.action == CREATE:
        league = e.new("league")
        where = f" in {leagues.league_name(league)}" if league else ""
        return f"Registered the team {e.name}{where}{at}."
    if e.action == DELETE:
        return f"Removed the team {e.name}{at}."
    if e.new("confirmed_at"):
        return f"Confirmed the team {e.name}{at}."
    changed = e.labels(StandInTeam)
    return f"Changed the team {e.name}: {changed}." if changed else None


def _invitation(e: _Entry):
    if e.about.get("institution") or e.value("kind") == Invitation.Kind.INSTITUTION_ADMIN:
        what = f"to act for the institution{e.institution()}"
    else:
        what = f"to the board: {e.about.get('seat', 'a seat')}"
    if e.action == CREATE:
        return f"Invited {e.reader.invitee(e.entry)} {what}."
    if e.action == DELETE:
        return f"Removed an invitation {what} that had run out."
    if e.new("accepted_at"):
        return f"Accepted the invitation {what}."
    if e.new("taken_back_at"):
        return f"Took back the invitation of {e.reader.invitee(e.entry)} {what}."
    return None


# ---- bylaws -------------------------------------------------------------------------------


def _requirements(keys) -> str:
    """The Federation's requirements that ``keys`` (``BylawsVersion.changed_clauses``) name."""
    found = [clause.place for clause in clauses.REQUIRED if clause.key in keys]
    found += [f"the rule “{rule.rule_title}”" for rule in federation.REQUIRED if rule.key in keys]
    return get_text_list(found, "and")


def _bylaws(e: _Entry):
    number = e.about.get("number", "")
    version = f"bylaws version {number}".strip()
    state = e.value("state")
    if e.action == DELETE:
        if state == BylawsVersion.State.DRAFT:
            return f"Discarded the draft of {version}."
        return f"Removed {version}."
    warning = ""
    failed = _json(e.new("changed_clauses")) if "changed_clauses" in e.changes else None
    if failed:
        warning = (
            " Saved although it goes against what the Federation requires: "
            f"{_requirements(failed)}."
        )
    if e.action == CREATE:
        if state == BylawsVersion.State.DRAFT:
            return f"Started a draft of {version}.{warning}"
        return f"Proposed {version} to the board.{warning}"
    moved = e.new("state")
    if moved == BylawsVersion.State.PROPOSED:
        return f"Proposed {version} to the board.{warning}"
    if moved == BylawsVersion.State.ADOPTED:
        return f"Closed the vote that adopted {version}."
    if moved == BylawsVersion.State.REJECTED:
        return f"Closed the vote that did not adopt {version}."
    if e.new("feedback_sent_on"):
        return f"Sent the draft of {version} for feedback."
    if not set(e.changes) - _SILENT:
        return None
    return f"Changed the draft of {version}.{warning}"


# ---- votes --------------------------------------------------------------------------------


def _count(e: _Entry) -> str:
    """What the closing counted, and what follows from it."""
    rows = e.data.get("count")
    rows = rows if isinstance(rows, list) else []
    counted = ", ".join(f"{row['label']} {row['votes']}" for row in rows)
    outcome = _json(e.new("outcome")) or {}
    if not outcome.get("decided") or not outcome.get("valid"):
        result = f"The result does not stand. {outcome.get('reason', '')}".strip()
    elif "passed" in outcome:
        result = "The motion passed." if outcome["passed"] else "The motion did not pass."
    else:
        winner = next((row["label"] for row in rows if row.get("won")), "")
        result = f"{winner} was elected." if winner else ""
    return " ".join(part for part in (f"Counted: {counted}." if counted else "", result) if part)


def _election(e: _Entry):
    title = e.election
    if e.action == CREATE:
        note = "Open vote." if e.new("ballot") == Election.Mode.OPEN else "Secret ballot."
        return f"Called the vote {title}.", note
    if e.action == DELETE:
        return f"Removed the vote {title}."
    state = e.new("state")
    if state == Election.State.VOTING:
        voters = e.data.get("voters")
        fixed = f" Voters fixed: {', '.join(voters)}." if isinstance(voters, list) else ""
        return f"Opened voting on {title}.{fixed}"
    if state == Election.State.CLOSED:
        return f"Closed voting on {title}. {_count(e)}".strip()
    changed = e.labels(Election)
    return f"Changed the vote {title}: {changed}." if changed else None


def _option(e: _Entry):
    user_id = e.about.get("user_id") if "user_id" in e.about else None
    if user_id is None:
        return None  # Yes, No and Abstain of a motion: part of calling it
    name, own = e.reader.person(user_id), e.by(user_id)
    if e.action == CREATE:
        if own:
            return f"Came forward as a candidate in {e.election}."
        return f"Entered {name} as a candidate in {e.election}."
    if e.action == DELETE:
        if own:
            return f"Withdrew as a candidate in {e.election}."
        return f"Removed {name} as a candidate in {e.election}."
    if "statement" in e.changes:
        return f"Changed the candidate statement in {e.election}."
    return None


def _endorsement(e: _Entry):
    candidate = e.about.get("candidate", "a candidate")
    if e.action == CREATE:
        return f"Endorsed {candidate} in {e.election}."
    if e.action == DELETE:
        return f"Took back the endorsement of {candidate} in {e.election}."
    return None


def _roll(e: _Entry):
    # Only a new key is a line: a replaced key and a key tied to its voter at opening are
    # changes of older rows that the new key's line and the opening already say.
    if e.action != CREATE:
        return None
    name = e.about.get("name") or e.new("voter_name") or SOMEBODY
    verb = "Replaced the key" if e.new("reissued") == "True" else "Entered a key"
    late = ", after voting had opened" if e.new("late") == "True" else ""
    return f"{verb} on the roll of {e.election} for {name}{late}."


def _open_vote(e: _Entry):
    if e.action != CREATE:
        return None
    option = e.about.get("option", "")
    team = f" for {e.about.get('voter')}" if e.about.get("team") and e.about.get("voter") else ""
    return f"Voted {option} on {e.election}{team}.", "Open vote."


_SENTENCES = {
    Region: _region,
    Member: _member,
    Seat: _seat,
    Institution: _institution,
    InstitutionAdmin: _institution_admin,
    StandInTeam: _team,
    Invitation: _invitation,
    BylawsVersion: _bylaws,
    Election: _election,
    Option: _option,
    Endorsement: _endorsement,
    RollEntry: _roll,
    OpenVote: _open_vote,
}
#: The models whose entries can be a line. ``Voter`` rows are logged and are no lines of
#: their own: the opening of the vote names them. ``Profile`` belongs to no region.
MODELS = tuple(_SENTENCES)


def line(entry: LogEntry, reader: Reader) -> Line | None:
    """The row for ``entry``, or None when it is no line of its own."""
    write = _SENTENCES.get(entry.content_type.model_class())
    found = write(_Entry(entry, reader)) if write else None
    if not found:
        return None
    text, note, letter = (found, "", None) if isinstance(found, str) else (*found, None)[:3]
    return Line(
        when=entry.timestamp,
        who=reader.who(entry),
        text=text,
        note=note,
        letter=letter,
        entry=entry.pk,
    )
