"""The soccer materials catalogue (#402): what each material kind is by default.

A tournament's host can change every value per league (requirement, hand-in, formats,
deadline, late rule, points, rubric); these are only what a fresh league starts with.
The rubric templates are versioned JSON in the repo (``soccer/material_templates/<year>/``),
holding the published 2026 RCJ numbers as editable defaults.
"""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

TEMPLATE_DIR = Path(__file__).resolve().parent / "material_templates"
CURRENT_YEAR = 2026


@dataclass(frozen=True)
class MaterialSpec:
    kind: str
    label: str
    requirement: str  # required / optional / off
    hand_in: str  # file / link / form
    file_formats: tuple[str, ...]
    max_file_mb: int | None
    ranking_points: int  # points when it counts toward the ranking
    counts_toward_ranking: bool
    order: int
    #: Collected and reviewed (reviewed / not reviewed) but gives no number and never feeds the
    #: ranking (V4-16).
    unscored: bool = False


#: TDP and poster required, video optional, engineering journal review-only (not scored in
#: the ranking), as decided for #402. Any of them can be switched off per tournament.
CATALOGUE: dict[str, MaterialSpec] = {
    spec.kind: spec
    for spec in [
        MaterialSpec("tdp", "Team description paper", "required", "form", (), None, 7, True, 1),
        MaterialSpec("poster", "Poster", "required", "file", ("pdf", "png", "jpg"), 20, 5, True, 2),
        MaterialSpec("video", "Short-form video", "optional", "link", (), None, 1, True, 3),
        MaterialSpec(
            "journal", "Engineering journal", "optional", "file", ("pdf",), 20, 0, False, 4, True
        ),
    ]
}
KINDS = tuple(CATALOGUE)


@cache
def _read_template(kind: str, year: int) -> str:
    return (TEMPLATE_DIR / str(year) / f"{kind}.json").read_text(encoding="utf-8")


def load_template(kind: str, year: int = CURRENT_YEAR) -> dict:
    """The rubric template of ``kind`` for ``year`` (versioned JSON in the repo). Every call
    returns a fresh copy: a league's rubric and scoring start from the template but are its
    own afterwards (#16), so no caller may hold a dict that another league's setup shares."""
    return json.loads(_read_template(kind, year))


def _question(qid, qtype, title, **extra):
    return {"question_id": qid, "type": qtype, "title": title, "required": False, **extra}


def blocks_for(kind: str, hand_in: str, label: str | None = None) -> list[dict]:
    """The team-facing question tree for an item handed in as ``hand_in``. ``kind`` is the
    item's template key (blank or unknown for an item made from scratch, which then needs
    ``label``, its name)."""
    spec = CATALOGUE.get(kind)
    label = label or (spec.label if spec else "Item")
    if hand_in == "file":
        questions = [_question("file", "file", f"{label} (file)")]
    elif hand_in == "link":
        questions = [_question("link", "url", f"Link to your {label.lower()}")]
    elif kind == "tdp":
        questions = [
            _question("electrical", "input", "Electrical design"),
            _question("mechanical", "input", "Mechanical design"),
            _question("software", "input", "Software and strategy"),
            _question("open_source", "url", "Link to your open-source repository (optional)"),
        ]
    else:
        questions = [_question("text", "input", f"{label} (text)")]
    return [{"block_id": "main", "title": label, "questions": questions}]


def deadline_shortcuts(tournament) -> list[dict]:
    """The deadline buttons of a material: ``[{"key", "label", "value"}]`` with ``value`` as a
    ``datetime-local`` string in the tournament's own time zone. "First day of the tournament"
    is midnight at the start of its first day, "Two weeks before" the same moment 14 days
    earlier, so teams hand in before the day they are reviewed or play."""
    from datetime import datetime, time, timedelta

    from core.models import tournament_tz

    tz = tournament_tz(tournament)
    first_day = datetime.combine(tournament.start_date, time(0, 0), tzinfo=tz)
    two_weeks_before = datetime.combine(
        tournament.start_date - timedelta(days=14), time(0, 0), tzinfo=tz
    )
    return [
        {
            "key": "first_day",
            "label": "First day of the tournament",
            "value": first_day.strftime("%Y-%m-%dT%H:%M"),
        },
        {
            "key": "two_weeks_before",
            "label": "Two weeks before",
            "value": two_weeks_before.strftime("%Y-%m-%dT%H:%M"),
        },
    ]
