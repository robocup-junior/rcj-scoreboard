"""The shared clash notice (Q5-5, Q6-5; SSC-024/025): what still clashes for a team in a stage.

One notice per stage and kind of clash, red first: matches that put a team in two places at
once, then matches dangerously close to a team's other schedule items (less than the rest
rule from its other match). It reads the stored schedule (``problems.team_clashes``), so it
goes away once the clash is moved. The same notice, with the same words, look and Resolve
button (``templates/components/clash_notice.html``), stands above the Calendar, a stage's
Fixtures page and the referee planner (``{% clash_notices %}``), and is the Dashboard's to-do
(``soccer.todo``). Resolve opens the stage's rest-clash page at its schedule problems.

There is no menu entry for that page: the notices and the to-do are the way in.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from django.urls import reverse

from core.models import Stage, TodoDismissal
from soccer.models import Match
from soccer.schedule import problems
from soccer.schedule import warnings as registry

#: Red before amber, in the order the notices are listed.
KINDS = (registry.TEAM_OVERLAP, registry.TEAM_REST)


@dataclass(frozen=True)
class ClashNotice:
    kind: str
    stage: Stage
    #: The later match of each clash, in start order.
    matches: tuple[Match, ...]
    #: ``(earlier pk, later pk)`` of every clash: the dismissal covers these pairs only.
    pairs: frozenset[tuple[int, int]]

    @property
    def count(self) -> int:
        return len(self.matches)

    @property
    def level(self) -> str:
        return registry.get(self.kind).level

    @property
    def where(self) -> str:
        return f"{self.stage.league.abbrev} {self.stage.name}"

    @property
    def text(self) -> str:
        return registry.clash_notice(self.kind, self.count, self.where)

    @property
    def todo_title(self) -> str:
        return registry.clash_todo(self.kind, self.count, self.where)

    @property
    def key(self) -> str:
        """The to-do key: dismissing it covers these clashes only. A new clash comes back, also
        one with a match already in the notice (a new earlier match for the same later one)."""
        digest = hashlib.sha1(
            ",".join(f"{a}-{b}" for a, b in sorted(self.pairs)).encode()
        ).hexdigest()[:12]
        return f"league:{self.stage.league_id}:clash:{self.kind}:{self.stage.pk}:{digest}"

    @property
    def pair_keys(self) -> tuple[str, ...]:
        """The notice's dismissal keys, one per clash: once a clash goes away (moved or played),
        the rest of a dismissed notice stays dismissed, and a new clash brings it back."""
        league = self.stage.league_id
        return tuple(f"league:{league}:clash:{self.kind}:{a}-{b}" for a, b in sorted(self.pairs))

    def is_dismissed(self, dismissed) -> bool:
        return dismissed.issuperset(self.pair_keys)

    @property
    def due(self):
        return self.matches[0].scheduled_start

    @property
    def url(self) -> str:
        league = self.stage.league
        return (
            reverse(
                "soccer:stage_rest_clashes",
                kwargs={
                    "slug": league.tournament.slug,
                    "abbrev": league.abbrev,
                    "pk": self.stage.pk,
                },
            )
            + "#schedule-problems"
        )


def clash_notices(tournament, matches=None) -> list[ClashNotice]:
    """Every stage's notices, red ones first, then by league and stage order. ``matches`` default to
    ``problems.matches_to_play``."""
    grouped: dict[tuple[str, int], dict[int, Match]] = {}
    pairs: dict[tuple[str, int], set[tuple[int, int]]] = {}
    for problem in problems.team_clashes(tournament, matches):
        match = problem.match
        group = (problem.kind, match.stage_id)
        grouped.setdefault(group, {})[match.pk] = match
        pairs.setdefault(group, set()).add((problem.other.pk, match.pk))
    notices = []
    for group, by_pk in grouped.items():
        matches = tuple(sorted(by_pk.values(), key=lambda m: (m.scheduled_start, m.pk)))
        notices.append(ClashNotice(group[0], matches[0].stage, matches, frozenset(pairs[group])))
    notices.sort(
        key=lambda n: (
            KINDS.index(n.kind),
            n.stage.league.order,
            n.stage.league_id,
            n.stage.order,
            n.stage.pk,
        )
    )
    return notices


def open_notices(tournament, league_ids, stage=None) -> list[ClashNotice]:
    """The notices of ``league_ids`` (of ``stage`` only, when given) whose to-do is not
    dismissed: a host who dismissed it chose to live with these clashes, also once some of them are
    gone."""
    notices = [
        n
        for n in clash_notices(tournament)
        if n.stage.league_id in league_ids and (stage is None or n.stage.pk == stage.pk)
    ]
    if not notices:
        return []
    dismissed = set(
        TodoDismissal.objects.filter(
            tournament=tournament, key__in=[k for n in notices for k in n.pair_keys]
        ).values_list("key", flat=True)
    )
    return [n for n in notices if not n.is_dismissed(dismissed)]
