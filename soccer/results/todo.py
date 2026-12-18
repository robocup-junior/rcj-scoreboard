"""The match note review to-do: "Review the note on match 12" before the team's next game.

``soccer.todo`` calls this where a league's stage items are built.
"""

from __future__ import annotations

from django.urls import reverse

from core.roles import Cap
from core.setup.todo import PHASE_STAGES


def note_review_items(league, ctx, matches) -> list:
    return [
        ctx.item(
            key=f"league:{league.pk}:match_note:{match.pk}",
            league=league,
            stage=match.stage,
            phase=PHASE_STAGES,
            step="match_note",
            title=f"Review the note on match {match.code}",
            hint=f"{match.home_label} vs {match.away_label}. Decide what the next referees should see.",
            url=reverse(
                "soccer:match_note_review",
                kwargs={"slug": ctx.tournament.slug, "number": match.number},
            ),
            cap=Cap.RESULTS_CORRECT,
            required=True,
            requires_confirmation=True,
            during_event=True,
            due=match.next_kickoff,
            done=False,
        )
        for match in matches
        if match.stage.league_id == league.pk
    ]
