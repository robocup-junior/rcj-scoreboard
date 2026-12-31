"""Own numbers a changed line leaves behind.

A league or a competition area gives its own number for a line that reaches it. When the line
is then set to count somewhere else, or no longer per competition area, such a number stops
counting and is on no page any more. The edit form asks before it deletes them, and the people
who edit the lists that held them are told (``core.locreq.mail``).
"""

import hashlib
from copy import copy
from dataclasses import dataclass

from core.locreq.models import ReqDifference, ReqEditor, ReqLine, ReqNode
from core.locreq.text import amount
from core.locreq.totals import Tree


@dataclass(frozen=True)
class Lost:
    """An own number that stops counting."""

    difference: ReqDifference
    line: ReqLine  # the line or part it was given for
    node: ReqNode  # who gave it

    @property
    def text(self) -> str:
        """``Rescue Line: Socket 4``, ``Arena, no. 2: Lamp not needed``."""
        given = self.difference
        where = f"{self.node.name}, no. {given.field_no}" if given.field_no else self.node.name
        number = "not needed" if given.not_needed else amount(given.quantity, self.line.unit)
        return f"{where}: {self.line.item.name} {number}"


def lost_numbers(tree: Tree, changed: ReqLine) -> list[Lost]:
    """The own numbers that count for a stored line and its parts and would not for
    ``changed``: that line as an edit form holds it, not saved yet."""
    stored = tree.lines_by_pk[changed.pk]
    pairs = [(stored, changed)]
    for part in tree.parts(stored):
        moved = copy(part)
        moved.reach = changed.reach  # a part goes where its line goes
        pairs.append((part, moved))
    given: dict[int, list[ReqDifference]] = {}
    for difference in tree.differences.values():
        given.setdefault(difference.line_id, []).append(difference)
    lost = []
    for before, after in pairs:
        for difference in given.get(before.pk, []):
            node, single = tree.nodes[difference.node_id], difference.field_no
            if tree.can_differ(before, node, single) and not tree.can_differ(after, node, single):
                lost.append(Lost(difference=difference, line=before, node=node))
    return sorted(lost, key=lambda one: (one.node.name, one.line.pk, one.difference.field_no))


def key(lost: list[Lost]) -> str:
    """Names exactly these numbers as they are stored now: the page that lists them sends it
    back, and a number that was changed or added since gives another key."""
    stamps = sorted(f"{one.difference.pk}:{one.difference.updated_at.isoformat()}" for one in lost)
    return hashlib.sha256("|".join(stamps).encode()).hexdigest()[:32]


def told(tree: Tree, lost: list[Lost], actor) -> dict:
    """``{user: [Lost]}``: who is told that their numbers are gone. For each number, everyone
    who may edit the list it is from: the editors of the level or league that gave it, or that
    its competition area belongs to, and of the levels above. Not ``actor``, who deletes them."""
    editors: dict[int, list] = {}
    named = ReqEditor.objects.filter(node__tournament=tree.tournament).select_related("user")
    for editor in named.order_by("user__email"):
        editors.setdefault(editor.node_id, []).append(editor.user)
    out: dict = {}
    for one in lost:
        chain = (one.node, *tree.ancestors(one.node))
        # By account: someone who edits two lists of the chain is told of the number once.
        users = {user.pk: user for node in chain for user in editors.get(node.pk, [])}
        for user in users.values():
            if user.pk != actor.pk and user.is_active and user.email:
                out.setdefault(user, []).append(one)
    return out
