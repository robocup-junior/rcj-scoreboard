"""Classify a CatiGoal ``league_stage`` name into a target Stage type.

Returns (stage_type, round_index). round_index is set for Swiss rounds
("SwissR3" -> 3) and for numbered group phases ("Groupphase 5" -> 5, which
the planner collapses into ONE round_robin stage played as rounds). Plain
round-robin / single-elim names return round_index=None.
"""

import re

ROUND_ROBIN = "round_robin"
SWISS = "swiss"
SINGLE_ELIM = "single_elim"
SKIP = "skip"  # non-competitive (Interview / Friendly)
UNKNOWN = "unknown"  # no rule matched; surfaced as a warning

_SWISS_RE = re.compile(r"^\s*Swiss\s*R?(\d+)\s*$", re.I)
_GP_NUM_RE = re.compile(r"group\s*phase\s*(\d+)\s*$", re.I)


def classify_stage(name):
    low = name.strip().lower()
    if low.startswith("interview") or "friendly" in low:
        return SKIP, None
    m = _SWISS_RE.match(name)
    if m:
        return SWISS, int(m.group(1))
    m = _GP_NUM_RE.search(name)
    if m:
        return ROUND_ROBIN, int(m.group(1))
    if "final" in low or "semi" in low:
        return SINGLE_ELIM, None
    if "group" in low or "round robin" in low or low == "rr" or low.startswith("stage"):
        return ROUND_ROBIN, None
    return UNKNOWN, None


def group_name_to_int(group_name):
    """'Group 2' -> 2; ' 1. Set' (finals leg) -> None; None -> None."""
    if not group_name:
        return None
    m = re.match(r"group\s*(\d+)$", group_name.strip(), re.I)
    return int(m.group(1)) if m else None


def finals_leg(group_name):
    """' 1. Set' -> 1 (finals leg index); else None."""
    if not group_name:
        return None
    m = re.match(r"(\d+)\.\s*set$", group_name.strip(), re.I)
    return int(m.group(1)) if m else None
