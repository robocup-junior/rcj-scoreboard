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
# A whole Swiss phase published as a single stage (no per-round breakdown),
# e.g. RCJI26's "Swiss" (vs RCJI25/RCJE26's "SwissR1".."SwissR7"). round_index
# is None — the planner gives it a one-round shell the host can extend.
_SWISS_BARE_RE = re.compile(r"^\s*swiss(\s+(system|stage|phase))?\s*$", re.I)
_GP_NUM_RE = re.compile(r"group\s*phase\s*(\d+)\s*$", re.I)

# Substrings (matched anywhere, case-insensitive) that mark a knockout /
# single-elimination bracket. "final" already covers quarter-/semi-final
# spellings; the bare "quarter"/"semi" entries also catch "Quarters"/"Semis".
# Deliberately NOT included: "bracket" — too generic (a bracket can be RR
# groups just as easily), so it stays UNKNOWN and is surfaced for review.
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
    "round of",  # "Round of 16"
    "last 16",
    "last 8",
    "last 4",
    "repechage",
    "third place",
    "3rd place",
    "bronze",
)
# Short abbreviations, matched only when they make up the whole stage name
# (optionally with a trailing leg number) so "sf" can't fire inside an
# unrelated word: QF, QF1, SF 2, GF, KO, RO16, RO 8.
_SINGLE_ELIM_ABBREV_RE = re.compile(r"^(?:(?:qf|sf|gf|ko)\s*\d*|ro\s*\d+)$", re.I)

# Substrings that mark a round-robin / group stage.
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
    if _SWISS_BARE_RE.match(name):
        return SWISS, None  # whole Swiss phase as one stage; rounds unknown
    m = _GP_NUM_RE.search(name)
    if m:
        return ROUND_ROBIN, int(m.group(1))
    # Single-elim before round-robin: a name carrying both (e.g. "Final Group")
    # is treated as a knockout, preserving the historical precedence.
    if any(k in low for k in _SINGLE_ELIM_KEYWORDS) or _SINGLE_ELIM_ABBREV_RE.match(low):
        return SINGLE_ELIM, None
    if any(k in low for k in _ROUND_ROBIN_KEYWORDS) or low == "rr" or low.startswith("stage"):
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
