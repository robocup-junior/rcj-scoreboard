"""``LeagueItems``: how a sport's provider (``<sport>/todo.py``) adds the to-dos of one league.

It owns what those items share in every sport: the key a dismissal is stored under, the phase
that puts them in order, whose stage a row belongs to and the usual values, so a provider only
says what an item is about.
"""

from __future__ import annotations

from django.urls import reverse

from core.models import League, Stage
from core.roles import Cap
from core.setup.todo import PHASE_SETUP, PHASE_STAGE_STEP, PHASE_STAGES, TodoContext, TodoItem
from core.text import counted


class LeagueItems(list[TodoItem]):
    """The league's items. An item is needed, open, undated and has no hint unless it says so."""

    def __init__(self, league: League, stages: list[Stage], ctx: TodoContext):
        super().__init__()
        self.league, self.ctx = league, ctx
        self._stages = {stage.pk: (index, stage) for index, stage in enumerate(stages)}

    def url(self, name: str, **kwargs) -> str:
        return reverse(name, kwargs={"slug": self.ctx.tournament.slug, **kwargs})

    def league_url(self, name: str, **kwargs) -> str:
        return self.url(name, abbrev=self.league.abbrev, **kwargs)

    def setup(self, number: int, step: str, **item) -> None:
        """An item of the setup checklist, due when the event starts."""
        self._add(
            item,
            key=f"league:{self.league.pk}:{step}",
            stage=None,
            phase=PHASE_SETUP + number,
            step=step,
            cap=Cap.LEAGUE_CONFIGURE,
            due=self.ctx.event_start,
        )

    def stage(self, stage_id: int | None, number: int, step: str, *, row=None, **item) -> None:
        """Item ``number`` of a stage: one of its own steps, or about ``row`` (a pk) in it.

        A stage of another league adds nothing, so a provider may offer the whole tournament's
        rows. ``None`` is the league's own item, after those of every stage.
        """
        if stage_id is None:
            index, stage = len(self._stages), None
        elif stage_id in self._stages:
            index, stage = self._stages[stage_id]
        else:
            return
        about = f"stage:{stage_id}:{step}" if row is None else f"{step}:{row}"
        self._add(
            item,
            key=f"league:{self.league.pk}:{about}",
            stage=stage,
            phase=PHASE_STAGES + index * PHASE_STAGE_STEP + number,
            step=step,
            cap=Cap.SCHEDULE_EDIT,
            due=None,
        )

    def teams(self) -> None:
        count = self.ctx.team_counts.get(self.league.pk, 0)
        self.setup(
            2,
            "teams",
            title="Add the teams",
            hint=f"{counted(count, 'team')} so far.",
            url=self.league_url("tournament:team_list"),
            done=count > 0,
        )

    def note_review(self, stage_id: int, step: str, **item) -> None:
        """A referee's or judge's note to decide on, ahead of the stages' own items."""
        self.stage(
            stage_id,
            0,
            step,
            phase=PHASE_STAGES,
            cap=Cap.RESULTS_CORRECT,
            requires_confirmation=True,
            during_event=True,
            **item,
        )

    def _add(self, item: dict, **usual) -> None:
        usual = {"league": self.league, "hint": "", "required": True, "done": False, **usual}
        self.append(self.ctx.item(**{**usual, **item}))
