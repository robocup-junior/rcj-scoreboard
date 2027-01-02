"""Grouping a stage's matches into rounds, groups or knockout rounds, for the progress board
and the publish table (``soccer.publish.matches.rounds_of``). Not a view: both import it."""

from django.utils.translation import gettext as _

from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS


def _group_by(matches, key):
    sections = {}
    for match in matches:
        sections.setdefault(key(match), []).append(match)
    return sections


def _numbered_sections(sections, label, missing_label):
    """``(title, matches)`` pairs in ascending key order, the ``None`` bucket last. ``label``
    takes the key as ``%(number)s``."""
    ordered = sorted(sections.items(), key=lambda item: (item[0] is None, item[0] or 0))
    return [(missing_label if key is None else label % {"number": key}, ms) for key, ms in ordered]


def _swiss_round_index(match):
    # Not enforced in the DB: flipping a stage to Swiss can leave rows without a round.
    return match.stage_round.index if match.stage_round_id else None


def _se_round_label(code: str) -> str:
    """Round label from an SE code ``"{abbrev}#{order}:{F|3RD|PO|SF1|QF1|R16:1}"``."""
    _stage, has_suffix, suffix = code.partition(":")
    if not has_suffix:
        return code
    if suffix == "F":
        return _("Final")
    if suffix == "3RD":
        return _("Third place")
    if suffix == "PO":
        return _("Play-off")
    if suffix.startswith("SF"):
        return _("Semi-finals")
    if suffix.startswith("QF"):
        return _("Quarter-finals")
    if suffix.startswith("R"):
        return _("Round of %(teams)s") % {"teams": suffix[1:].partition(":")[0]}
    return suffix


def sections(stage, matches):
    """``[(title, matches)]`` in display order: groups (round robin), rounds (Swiss) or
    knockout rounds; one "All matches" section for other stage types."""
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        grouped = _group_by(matches, lambda m: m.group)
        return _numbered_sections(grouped, _("Group %(number)s"), _("Ungrouped"))
    if stage.stage_type == STAGE_TYPE_SWISS:
        grouped = _group_by(matches, _swiss_round_index)
        return _numbered_sections(grouped, _("Round %(number)s"), _("Unscheduled round"))
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        # First-appearance order of the sequence-ordered matches follows the bracket.
        return list(_group_by(matches, lambda m: _se_round_label(m.code)).items())
    return [(_("All matches"), matches)]
