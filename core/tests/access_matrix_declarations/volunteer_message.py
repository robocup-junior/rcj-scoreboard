"""The access matrix part for the emails volunteers get by hand: the page Email volunteers and the
message templates. Who reaches whom, and who changes which template, is in
test_volunteer_message.py."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import (
    Rule,
    holds,
    loc_member,
)

_TEMPLATES = Rule(
    lambda c, w: holds(c, Cap.MAIL_TEMPLATES_MANAGE, None) or loc_member(c, w),
    "mail.templates.manage holders, and the LOC",
)
_OUTGOING = Rule(
    lambda c, w: holds(c, Cap.MAIL_SEND, None) or loc_member(c, w),
    "mail.send holders, and the LOC (the emails to volunteers)",
)
#: The template of the world is the organizers'.
_ORGANIZERS = Rule(
    lambda c, w: (
        holds(c, Cap.TOURNAMENT_SETTINGS, None) or holds(c, Cap.TOURNAMENT_VOLUNTEERS_MANAGE, None)
    ),
    "the organizers: a committee and the LOC only change templates of their own group",
)

# Capability views the LOC opens too: pinned by an EXCEPTIONS rule instead.
ANY_OF_CAPS = frozenset({"tournament:mail_outgoing", "tournament:mail_detail"})

EXCEPTIONS = {
    "tournament:mail_outgoing": _OUTGOING,
    "tournament:mail_detail": _OUTGOING,
    "tournament:mail_volunteers": Rule(
        lambda c, w: holds(c, Cap.VOLUNTEERS_MANAGE, None) or loc_member(c, w),
        "the organizers, the LOC and the league committees",
    ),
    **{f"tournament:mail_template_{name}": _TEMPLATES for name in ("list", "create", "save_as")},
    "tournament:mail_template_edit": _ORGANIZERS,
    "tournament:mail_template_delete": _ORGANIZERS,
}
