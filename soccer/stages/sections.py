"""Grouping a stage's matches into rounds, groups or knockout rounds, for the progress board
and the publish table (``soccer.publish.matches.rounds_of``). Not a view: both import it."""

from soccer.fixtures.rounds import round_of
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS


def _group_by(matches, key):
    sections = {}
    for match in matches:
        sections.setdefault(key(match), []).append(match)
    return sections


def _numbered_sections(sections, label, missing_label):
    """``(title, matches)`` pairs in ascending key order, the ``None`` bucket last."""
    ordered = sorted(sections.items(), key=lambda item: (item[0] is None, item[0] or 0))
    return [(missing_label if key is None else f"{label} {key}", ms) for key, ms in ordered]


def _swiss_round_index(match):
    # Not enforced in the DB: flipping a stage to Swiss can leave rows without a round.
    return match.stage_round.index if match.stage_round_id else None


def _knockout_round(match) -> str | None:
    """The round the code ``"{abbrev}#{order}:{F|3RD|PO|SF1|QF1|R16:1}"`` names."""
    found = round_of(match.code.partition(":")[2])
    return found and found.title


def sections(stage, matches):
    """``[(title, matches)]`` in display order: groups (round robin), rounds (Swiss) or
    knockout rounds; one "All matches" section for other stage types."""
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _numbered_sections(_group_by(matches, lambda m: m.group), "Group", "Ungrouped")
    if stage.stage_type == STAGE_TYPE_SWISS:
        grouped = _group_by(matches, _swiss_round_index)
        return _numbered_sections(grouped, "Round", "Unscheduled round")
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        # First-appearance order of the sequence-ordered matches follows the bracket.
        grouped = _group_by(matches, _knockout_round)
        unnamed = "Other matches" if len(grouped) > 1 else "All matches"
        return [(title or unnamed, ms) for title, ms in grouped.items()]
    return [("All matches", matches)]
