"""Conflicts of interest between referees and teams (#382, #393).

Three rules, each switched per tournament on its schedule settings:

- ``team``: a conflict recorded on the referee (``RefereeTeamConflict``, #393);
- ``organization``: the referee and the team share an organization or school;
- ``region``: the referee and the team share an RCJ region.

Only the recorded rule is stored. The two affiliation rules are derived when read, so a
changed organization or region takes effect at once and a blank value never matches.
This module is the one place that computes them; auto-place, the schedule editor, the
manual picker and the model's own checks all call it.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext

from core.affiliation import organization_keys, regions_overlap

KIND_TEAM = "team"
KIND_ORGANIZATION = "organization"
KIND_REGION = "region"
KINDS = (KIND_TEAM, KIND_ORGANIZATION, KIND_REGION)

# How a kind reads in a conflict label; the recorded kind needs no note.
KIND_NOTE = {
    KIND_ORGANIZATION: gettext_lazy("same organization"),
    KIND_REGION: gettext_lazy("same region"),
}


@dataclass(frozen=True)
class ConflictRules:
    """Which conflict rules a tournament applies (all on by default)."""

    team: bool = True
    organization: bool = True
    region: bool = True

    @classmethod
    def for_tournament(cls, tournament_id: int) -> ConflictRules:
        from soccer.models import ScheduleTemplate

        row = (
            ScheduleTemplate.objects.filter(tournament_id=tournament_id)
            .values_list(
                "conflict_rule_recorded", "conflict_rule_organization", "conflict_rule_region"
            )
            .first()
        )
        return cls(*row) if row else cls()


def affiliation_kinds(
    referee_organizations, referee_regions, team_organizations, team_regions, rules: ConflictRules
) -> frozenset[str]:
    """The affiliation rules (switched on in ``rules``) that a referee and a team trip."""
    kinds = set()
    if rules.organization and organization_keys(referee_organizations) & organization_keys(
        team_organizations
    ):
        kinds.add(KIND_ORGANIZATION)
    if rules.region and regions_overlap(referee_regions, team_regions):
        kinds.add(KIND_REGION)
    return frozenset(kinds)


def conflict_map(
    referee_ids: Collection[int],
    team_ids: Collection[int],
    rules: ConflictRules | None = None,
    *,
    tournament_id: int | None = None,
) -> dict[int, dict[int, frozenset[str]]]:
    """``{referee_id: {team_id: kinds}}`` for the referees and teams given.

    Three queries, whatever the sizes. Pass ``tournament_id`` (or ``rules``) to say which
    tournament's switches apply; with neither, every rule is on.
    """
    from core.models import Team
    from soccer.models import Referee, RefereeTeamConflict

    if rules is None:
        rules = ConflictRules.for_tournament(tournament_id) if tournament_id else ConflictRules()
    referee_ids, team_ids = set(referee_ids), set(team_ids)
    found: dict[int, dict[int, set[str]]] = {}

    def add(referee_id, team_id, kinds):
        if kinds:
            found.setdefault(referee_id, {}).setdefault(team_id, set()).update(kinds)

    if not referee_ids or not team_ids:
        return {}
    if rules.team:
        recorded = RefereeTeamConflict.objects.filter(
            referee_id__in=referee_ids, team_id__in=team_ids
        )
        for referee_id, team_id in recorded.values_list("referee_id", "team_id"):
            add(referee_id, team_id, {KIND_TEAM})
    if rules.organization or rules.region:
        referees = list(
            Referee.objects.filter(pk__in=referee_ids).values_list("pk", "organizations", "regions")
        )
        teams = list(
            Team.objects.filter(pk__in=team_ids).values_list("pk", "organizations", "regions")
        )
        # Index the teams by organization key and region once, so each referee only meets
        # the teams that share one of its values (not every referee against every team).
        by_organization: dict[str, list[int]] = {}
        by_region: dict[str, list[int]] = {}
        for team_id, team_orgs, team_regions in teams:
            for key in organization_keys(team_orgs):
                by_organization.setdefault(key, []).append(team_id)
            for region in set(team_regions or ()):
                by_region.setdefault(region, []).append(team_id)
        for referee_id, ref_orgs, ref_regions in referees:
            if rules.organization:
                for key in organization_keys(ref_orgs):
                    for team_id in by_organization.get(key, ()):
                        add(referee_id, team_id, {KIND_ORGANIZATION})
            if rules.region:
                for region in set(ref_regions or ()):
                    for team_id in by_region.get(region, ()):
                        add(referee_id, team_id, {KIND_REGION})
    return {
        referee_id: {team_id: frozenset(kinds) for team_id, kinds in teams_.items()}
        for referee_id, teams_ in found.items()
    }


def conflicts_for_tournament(tournament) -> dict[int, dict[int, frozenset[str]]]:
    """:func:`conflict_map` for the tournament's active referees against all its teams."""
    from core.models import Team
    from soccer.models import Referee

    return conflict_map(
        Referee.objects.filter(tournament=tournament, active=True).values_list("pk", flat=True),
        Team.objects.filter(league__tournament=tournament).values_list("pk", flat=True),
        ConflictRules.for_tournament(tournament.pk),
    )


def side_text(side: str, team_name: str, kinds: Collection[str] | None) -> str:
    """``"home team (Alpha)"``, or ``"home team (Alpha: same region)"`` for a derived conflict."""
    notes = [str(KIND_NOTE[kind]) for kind in KIND_NOTE if kinds and kind in kinds]
    if notes and KIND_TEAM in kinds:
        notes.insert(0, pgettext("conflict of interest", "recorded"))
    team = f"{team_name}: {', '.join(notes)}" if notes else team_name
    if side == "home":
        return pgettext("conflict of interest with the", "home team (%(team)s)") % {"team": team}
    return pgettext("conflict of interest with the", "away team (%(team)s)") % {"team": team}


def label(match, conflicted: Collection[int] | Mapping[int, Collection[str]]) -> str | None:
    """``"conflict of interest with the home team (Alpha)"`` for ``match``'s sides in
    ``conflicted``: team ids, or a ``{team_id: kinds}`` mapping that names derived reasons.

    The one wording of the conflict rule (match page, schedule editor, model validation).
    Names every conflicted side, so a host doesn't fix one and then discover the other,
    and never the host-only ``reason``.
    """
    kinds_of = conflicted if isinstance(conflicted, Mapping) else {}
    sides = []
    for side in ("home", "away"):
        team_id = getattr(match, f"{side}_team_id")
        if team_id is not None and team_id in conflicted:
            name = getattr(match, f"{side}_team").name
            sides.append(side_text(side, name, kinds_of.get(team_id)))
    if not sides:
        return None
    if len(sides) == 2:
        sides = [_("%(words)s and %(last)s") % {"words": sides[0], "last": sides[1]}]
    return _("conflict of interest with the %(teams)s") % {"teams": sides[0]}
