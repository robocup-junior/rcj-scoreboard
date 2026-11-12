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
    #: Who the item is for when it is added: ``"league"`` (a standard item of every league, with
    #: a rubric template) or ``"everyone"`` (an unscored item for every team, added by hand in the
    #: Everyone group; it has no rubric and is never part of "Use the standard items").
    scope: str = "league"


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
        MaterialSpec(
            "community_award",
            "Community award vote",
            "optional",
            "form",
            (),
            None,
            0,
            False,
            5,
            True,
            "everyone",
        ),
    ]
}
#: The standard league items: the templates with a rubric that "Use the standard items" adds.
STANDARD: dict[str, MaterialSpec] = {k: v for k, v in CATALOGUE.items() if v.scope == "league"}
KINDS = tuple(STANDARD)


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
    """The deadline buttons of an item: ``[{"key", "label", "value", "zone", "past"}]``. Both give
    23:59 "Anywhere on Earth" (UTC-12) on the day: ``value`` is that wall time as a
    ``datetime-local`` string and ``zone`` is ``"aoe"``, so a hand-in made any time on the day is
    on time for every team. "First day of the tournament" is its first day, "Two weeks before"
    the day 14 days earlier. ``past``: that moment has already gone by."""
    from datetime import UTC, datetime, time, timedelta, timezone

    aoe = timezone(timedelta(hours=-12))
    first_day = tournament.start_date
    two_weeks_before = first_day - timedelta(days=14)
    now = datetime.now(UTC)

    def past(day):
        return datetime.combine(day, time(23, 59), tzinfo=aoe) < now

    return [
        {
            "key": "first_day",
            "label": "First day of the tournament",
            "value": f"{first_day:%Y-%m-%d}T23:59",
            "zone": "aoe",
            "past": past(first_day),
        },
        {
            "key": "two_weeks_before",
            "label": "Two weeks before",
            "value": f"{two_weeks_before:%Y-%m-%d}T23:59",
            "zone": "aoe",
            "past": past(two_weeks_before),
        },
    ]
