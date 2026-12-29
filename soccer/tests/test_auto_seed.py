"""soccer.services.auto_seed: seed an SE stage from its source stage's standings."""

import pytest
from django.utils import timezone

from core.models import Stage, StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    TeamFactory,
)
from soccer.models import (
    SoccerStageConfig,
)
from soccer.results.standings import Row
from soccer.services import AutoSeedError
from soccer.services.auto_seed import _detect_cut_tie, auto_seed_from_source
from soccer.tests.auto_seed_helpers import _link, _source, _target
from tests.audit_guard import unlogged_writes


def _rows(*specs):
    """``("B", 6, 2, True)`` -> a Row for team "B" on 6 points, GD 2, fallback-resolved."""
    rows = []
    for name, points, goal_diff, *resolved in specs:
        row = Row(team=name, points=points, goal_diff=goal_diff)
        row.resolved_by_fallback = bool(resolved and resolved[0])
        rows.append(row)
    return rows


@pytest.mark.parametrize(
    ("rows", "n", "tied"),
    [
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 6, 2, True), ("D", 0, -4)), 2, "BC"),
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 6, 2), ("D", 0, -4)), 2, ""),  # H2H decided it
        (
            _rows(("A", 9, 3), ("B", 4, 0), ("C", 4, 0, True), ("D", 4, 0, True), ("E", 0, -3)),
            3,
            "BCD",
        ),
        # A page playoff cuts at 3: the tie sits across the 3rd/4th boundary.
        (_rows(("A", 9, 3), ("B", 6, 1), ("C", 4, 0), ("D", 4, 0, True), ("E", 0, -3)), 3, "CD"),
    ],
)
def test_detect_cut_tie(rows, n, tied):
    assert "".join(_detect_cut_tie(rows, n=n)) == tied


@pytest.mark.django_db
def test_refusals():
    source, teams = _source(4)

    def refused(target, message):
        with pytest.raises(AutoSeedError, match=message):
            auto_seed_from_source(Stage.objects.get(pk=target.pk))
        assert not [e for e in target.entries.all() if e.seed], message

    target = _target(source)
    with unlogged_writes("test data: a config no form would save"):
        SoccerStageConfig.objects.filter(stage=target).update(se_bracket_size=None, rr_legs=1)
    refused(target, "no se_bracket_size")

    other_league = LeagueFactory(tournament=source.league.tournament)
    refused(_target(source, league=other_league), "same league")
    refused(_target(source, order=0), "before")
    itself = _target(source, order=4)
    _link(itself, itself)
    refused(itself, "itself")

    for order, status in ((5, StageEntry.Status.ADVANCED), (6, StageEntry.Status.ELIMINATED)):
        target = _target(source, order=order)
        StageEntryFactory(stage=target, status=status)
        refused(target, status.value)

    target = _target(source, order=7)
    entry = StageEntryFactory(stage=target)
    with unlogged_writes("test data: a frozen entry"):
        StageEntry.objects.filter(pk=entry.pk).update(frozen_at=timezone.now())
    refused(target, "frozen")

    # bulk_create skips StageEntry.clean, so the service re-checks the league itself.
    foreign = TeamFactory(league=LeagueFactory(), name="Foreign")
    with unlogged_writes("test data: a team from another league"):
        source.entries.filter(team=teams[0]).update(team=foreign)
    target = _target(source, order=8)
    refused(target, "not in")
    assert not target.entries.exists()
