"""Classify a CatiGoal ``league_stage`` name into a target Stage type.

``classify_stage`` returns (stage_type, round_index); the index is set for
Swiss rounds ("SwissR3" -> 3) and numbered group phases ("Groupphase 5" -> 5,
collapsed by the planner into one round-robin stage played as rounds).
"""

import re

ROUND_ROBIN = "round_robin"
SWISS = "swiss"
SINGLE_ELIM = "single_elim"
SKIP = "skip"  # non-competitive (Interview / Friendly)
UNKNOWN = "unknown"  # no rule matched; surfaced as a warning

_SWISS_RE = re.compile(r"^\s*Swiss\s*R?(\d+)\s*$", re.I)
_GP_NUM_RE = re.compile(r"group\s*phase\s*(\d+)\s*$", re.I)

# "bracket" is deliberately absent (too generic) and stays UNKNOWN for review.
_SINGLE_ELIM_KEYWORDS = (
    "final",
    "semi",
    "quarter",
    "playoff",
    "play-off",
    "play off",
    "knockout",
    "knock-out",
    "knock out",
    "elimination",
    "round of",
    "last 16",
    "last 8",
    "last 4",
    "repechage",
    "third place",
    "3rd place",
    "bronze",
)
# Abbreviations only as the whole name (optional leg number): QF, SF 2, GF, KO, RO16.
_SINGLE_ELIM_ABBREV_RE = re.compile(r"^(?:(?:qf|sf|gf|ko)\s*\d*|ro\s*\d+)$", re.I)
_ROUND_ROBIN_KEYWORDS = (
    "group",
    "round robin",
    "round-robin",
    "pool",
    "preliminary",
    "prelim",
    "division",
    "league",
)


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
    # Knockout wins over round-robin when a name carries both ("Final Group").
    if any(k in low for k in _SINGLE_ELIM_KEYWORDS) or _SINGLE_ELIM_ABBREV_RE.match(low):
        return SINGLE_ELIM, None
    if any(k in low for k in _ROUND_ROBIN_KEYWORDS) or low == "rr" or low.startswith("stage"):
        return ROUND_ROBIN, None
    return UNKNOWN, None


def _leading_int(pattern, value):
    m = re.match(pattern, value.strip(), re.I) if value else None
    return int(m.group(1)) if m else None


def group_name_to_int(group_name):
    """'Group 2' -> 2; finals legs (' 1. Set') and None -> None."""
    return _leading_int(r"group\s*(\d+)$", group_name)


def finals_leg(group_name):
    """' 1. Set' -> 1; else None."""
    return _leading_int(r"(\d+)\.\s*set$", group_name)
