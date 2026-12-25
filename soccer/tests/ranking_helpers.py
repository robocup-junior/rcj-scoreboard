"""Helpers shared between tests, moved out of ``test_ranking``."""

from django.db import transaction

from core.models import StageEntry
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.results.stage_ranking import final_ranking
from soccer.tests.factories import make_soccer_stage, report_match

S = Match.Status


def _label(match):
    return match.code.partition(":")[2]


class Knockout:
    """A generated bracket whose teams are addressed by entry seed."""

    def __init__(self, stage, entries):
        self.stage = stage
        self.team = {e.seed: e.team for e in entries}
        self.seed = {e.team_id: e.seed for e in entries}

    def play(self, *, upsets=(), skip=(), **per_label):
        """Report every match in bracket order; the better seed wins unless the label is in
        ``upsets``. ``skip`` leaves labels scheduled; ``per_label`` maps a label to a status."""
        with transaction.atomic():
            for match in self.stage.matches.order_by("sequence"):
                label = _label(match)
                if label in skip:
                    continue
                match.refresh_from_db()
                home_wins = self.seed[match.home_team_id] < self.seed[match.away_team_id]
                if label in upsets:
                    home_wins = not home_wins
                goals = (1, 0) if home_wins else (0, 1)
                if label in per_label:
                    status = per_label[label]
                    if status == S.CANCELLED:
                        report_match(match, None, None, status=status)
                    else:
                        points = (3, 0) if home_wins else (0, 3)
                        goals = (0, 0) if status == S.WITHDRAWN_FORFEIT else (None, None)
                        report_match(
                            match,
                            *goals,
                            status=status,
                            home_points=points[0],
                            away_points=points[1],
                        )
                else:
                    report_match(match, *goals)
                if match.home_team_id and match.away_team_id:
                    resolve_downstream_placeholders(match)

    def ranking(self):
        return final_ranking(self.stage)

    def places(self):
        """``[(place, seed)]`` in listed order; seed is ``None`` for an outsider."""
        return [(r.place, self.seed.get(r.team.id)) for r in self.ranking().rows]


def knockout(size, *, teams=None, third=True, seeded=True, source=None, **config):
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=teams or size,
        se_bracket_size=size,
        third_place_match=third,
        seed_source_stage=source,
        **config,
    )
    if not seeded:
        StageEntry.objects.filter(stage=stage).update(seed=None)
        for entry in entries:
            entry.seed = None
    generate_fixtures(stage)
    return Knockout(stage, entries)
