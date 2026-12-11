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
        """The to-do key: dismissing it covers these matches only, a new clash comes back."""
        digest = hashlib.sha1(
            ",".join(str(m.pk) for m in sorted(self.matches, key=lambda m: m.pk)).encode()
        ).hexdigest()[:12]
        return f"league:{self.stage.league_id}:clash:{self.kind}:{self.stage.pk}:{digest}"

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


def clash_notices(tournament) -> list[ClashNotice]:
    """Every stage's notices, red ones first, then by league and stage order."""
    grouped: dict[tuple[str, int], dict[int, Match]] = {}
    for problem in problems.team_clashes(tournament):
        match = problem.match
        grouped.setdefault((problem.kind, match.stage_id), {})[match.pk] = match
    notices = []
    for (kind, _stage_id), by_pk in grouped.items():
        matches = tuple(sorted(by_pk.values(), key=lambda m: (m.scheduled_start, m.pk)))
        notices.append(ClashNotice(kind, matches[0].stage, matches))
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
    dismissed: a host who dismissed it chose to live with these clashes."""
    notices = [
        n
        for n in clash_notices(tournament)
        if n.stage.league_id in league_ids and (stage is None or n.stage.pk == stage.pk)
    ]
    if not notices:
        return []
    dismissed = set(
        TodoDismissal.objects.filter(
            tournament=tournament, key__in=[n.key for n in notices]
        ).values_list("key", flat=True)
    )
    return [n for n in notices if n.key not in dismissed]
