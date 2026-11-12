"""Default join links (P-V1): one "<Discipline> volunteers" link per discipline that has a league.

Created on the first visit of the Volunteer Accounts step; afterwards every setting of a link
(label, roles, auto-approve, on/off) is the host's to edit. The creation is idempotent by label,
so a link the host turned off, edited or deleted-and-recreated by hand is never created again
under the same label.
"""

from __future__ import annotations

from core.models import JoinLink, League
from core.roles import ROLES

NO_ROLES_WARNING = "No roles: whoever joins gets nothing to do."


def discipline_label(league_type: str) -> str:
    return f"{League.Type(league_type).label} volunteers"


def discipline_role_keys(league_type: str) -> list[str]:
    """The non-committee roles of a discipline (empty for one without roles, e.g. OnStage)."""
    return [r.key for r in ROLES.values() if r.sport.value == league_type and not r.committee]


def ensure_default_join_links(tournament, actor=None) -> list[JoinLink]:
    """Create the missing default links; returns the ones created now."""
    present = set(tournament.leagues.values_list("league_type", flat=True))
    existing = set(tournament.join_links.values_list("label", flat=True))
    created = []
    for value, _label in League.Type.ordered_choices():
        if value not in present:
            continue
        label = discipline_label(value)
        if label in existing:
            continue
        created.append(
            JoinLink.create_for(
                tournament,
                created_by=actor,
                label=label,
                seed_discipline=value,
                role_keys=discipline_role_keys(value),
                auto_approve=True,
            )
        )
    return created
