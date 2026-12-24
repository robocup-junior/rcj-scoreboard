"""Classify a CatiGoal ``league_stage`` name into a target Stage type."""

import re

ROUND_ROBIN = "round_robin"
SWISS = "swiss"
SINGLE_ELIM = "single_elim"
SKIP = "skip"  # non-competitive (Interview / Friendly)
UNKNOWN = "unknown"  # no rule matched; surfaced as a warning

_SWISS_RE = re.compile(r"^\s*Swiss\s*R?(\d+)\s*$", re.I)
# A whole Swiss phase published as one stage (RCJI26), so no round number.
_SWISS_BARE_RE = re.compile(r"^\s*swiss(\s+(system|stage|phase))?\s*$", re.I)
_GP_NUM_RE = re.compile(r"group\s*phase\s*(\d+)\s*$", re.I)

# "bracket" is deliberately absent (too generic) and stays UNKNOWN for review.
_SINGLE_ELIM_RE = re.compile(
    r"final|semi|quarter|play[- ]?off|knock[- ]?out|elimination|round of|last (?:16|8|4)"
    r"|repechage|(?:third|3rd) place|bronze"
)
# Abbreviations only as the whole name (optional leg number): QF, SF 2, GF, KO, RO16.
_SINGLE_ELIM_ABBREV_RE = re.compile(r"^(?:(?:qf|sf|gf|ko)\s*\d*|ro\s*\d+)$", re.I)
_EARLIER_FINAL_RE = re.compile(r"semi|quarter|\d\s*/\s*\d")  # not the final itself
_ROUND_ROBIN_RE = re.compile(r"group|round[- ]robin|pool|prelim|division|league")


def is_interview(name):
    """A stage name that is an interview slot: a non-game event, not a friendly game."""
    return name.strip().lower().startswith("interview")


def classify_stage(name):
    """``(stage_type, round_index)``; the index is set for "SwissR3" and "Groupphase 5"."""
    low = name.strip().lower()
    if low.startswith("interview") or "friendly" in low:
        return SKIP, None
    m = _SWISS_RE.match(name)
    if m:
        return SWISS, int(m.group(1))
    if _SWISS_BARE_RE.match(name):
        return SWISS, None
    m = _GP_NUM_RE.search(name)
    if m:
        return ROUND_ROBIN, int(m.group(1))
    # Knockout wins over round-robin when a name carries both ("Final Group").
    if _SINGLE_ELIM_RE.search(low) or _SINGLE_ELIM_ABBREV_RE.match(low):
        return SINGLE_ELIM, None
    if _ROUND_ROBIN_RE.search(low) or low == "rr" or low.startswith("stage"):
        return ROUND_ROBIN, None
    return UNKNOWN, None


def final_set(stage_name, group_name):
    """1 or 2 for the " 1. Set" and " 2. Set" of a "Finals" stage, else None."""
    low = stage_name.lower()
    if "final" not in low or _EARLIER_FINAL_RE.search(low):
        return None
    m = re.fullmatch(r"\s*([12])\.\s*set\s*", group_name or "", re.I)
    return int(m.group(1)) if m else None


def group_name_to_int(group_name):
    """'Group 2' -> 2; finals legs (' 1. Set') and None -> None."""
    m = re.match(r"group\s*(\d+)$", group_name.strip(), re.I) if group_name else None
    return int(m.group(1)) if m else None
