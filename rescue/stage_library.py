"""A site library whose copies belong to stages: the element types and the Line tiles.

A stage gets its copies when it is made. Each remembers what it was given (``source_hash``) and
whether it was edited in the stage (``edited``), so "Update from the site library" adds what the
stage lacks, brings the copies nobody edited up to date and leaves the edited ones alone.
"""

from contextlib import nullcontext
from dataclasses import dataclass, field

from auditlog.context import disable_auditlog
from django.db import transaction

from core.activity.audit import log_change
from core.library import Library
from core.names import free_name_in
from rescue.rules.models import RescueStageRules


def counted(items, noun: str) -> str:
    return f"{len(items)} {noun}{'s' if len(items) != 1 else ''}"


@dataclass
class Plan:
    """What "Update from the site library" does: the library rows the stage has no copy of
    (``add``), the copies that take the library's newer version (``refresh``) and those that keep
    their edits instead (``kept``). True when it changes anything."""

    noun: str
    add: list = field(default_factory=list)
    refresh: list = field(default_factory=list)
    kept: list = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.add or self.refresh)

    def text(self, filter_text: str) -> str:
        """The sentence that says it beforehand; ``filter_text`` names the part looked at."""
        parts = [counted(self.add, f"new {self.noun}")] if self.add else []
        if self.refresh:
            parts.append(counted(self.refresh, "newer version"))
        said = [f"The site library has {' and '.join(parts)} for {filter_text}."] if parts else []
        if self.kept:
            names = ", ".join(row.name for row in self.kept)
            verbs = ("were", "keep") if len(self.kept) != 1 else ("was", "keeps")
            said.append(f"{names} {verbs[0]} changed here and {verbs[1]} the edits.")
        return " ".join(said) or f"The {self.noun}s here match the site library for {filter_text}."


class StageLibrary(Library):
    owner = "stage"
    #: What a row is called.
    noun = ""
    #: The change that a stage's summary entry in the Activity log names.
    log_key = ""

    def content_hash(self, row) -> str:
        """The hash of what a copy takes of ``row``."""
        raise NotImplementedError

    def name_for(self, row, owner):
        return free_name_in(self.beside(row, owner), row.name)

    def fill(self, copy, row, **own):
        copy.source_hash = self.content_hash(row) if copy.source else ""
        copy.edited = False
        return super().fill(copy, row, **own)

    def update(self, copy):
        """A copy takes the name of the library's row too, made free among its stage's rows."""
        row = copy.source or copy
        others = self.beside(row, copy.stage).exclude(pk=copy.pk)
        super().update(copy, name=free_name_in(others, row.name))

    def changed(self, copy) -> bool:
        """Whether ``copy`` was edited in its stage."""
        return copy.source_id is not None and copy.edited

    def newer(self, copy) -> bool:
        """Whether the library's row is not what ``copy`` was last given."""
        return copy.source is not None and self.content_hash(copy.source) != copy.source_hash

    def plan(self, stage, sites) -> Plan:
        """What bringing ``stage`` up to date with ``sites`` (library rows) does."""
        rows = self.rows(stage).select_related("source")
        copies = {row.source_id: row for row in rows if row.source_id}
        plan = Plan(self.noun)
        for site in sites:
            copy = copies.get(site.pk)
            if copy is None:
                plan.add.append(site)
            elif self.newer(copy):
                (plan.kept if copy.edited else plan.refresh).append(copy)
        return plan

    def write(self, stage, plan: Plan) -> list:
        """Carry out ``plan``; returns the rows written."""
        made = [self.copy(site, stage) for site in plan.add]
        for copy in plan.refresh:
            self.update(copy)
        return [*made, *plan.refresh]

    def remark(self, rows) -> str:
        """What else to say of the ``rows`` an update wrote."""
        return ""

    @transaction.atomic
    def _write_as_one(self, stage, plan: Plan) -> list:
        # A stage with no rules row has nowhere to log the summary: its rows log themselves.
        summary = RescueStageRules.objects.filter(stage=stage).exists()
        with disable_auditlog() if summary else nullcontext():
            return self.write(stage, plan)

    def summarize(self, stage, text: str) -> None:
        """The one Activity entry, on the stage's rules, for a change of many rows."""
        link = RescueStageRules.objects.filter(stage=stage).first()
        if link is not None:
            log_change(link, changes={self.log_key: ["", text]})

    def apply(self, stage, plan: Plan, where="") -> str:
        """Carry out ``plan`` with one Activity entry (``where``: the part of the library it is
        for). Returns the sentence for the page."""
        rows = self._write_as_one(stage, plan)
        text = f"{len(plan.add)} added, {len(plan.refresh)} updated"
        if plan.kept:
            text += f", {len(plan.kept)} kept with their edits"
        text += self.remark(rows)
        self.summarize(stage, f"Update from the site library{where}: {text}")
        return text + "."

    def provision(self, stage, sites, where="") -> int:
        """Give a new ``stage`` a copy of each of ``sites`` it lacks, with one Activity entry.
        Returns how many."""
        rows = self._write_as_one(stage, Plan(self.noun, add=self.plan(stage, sites).add))
        self.summarize(
            stage,
            f"{counted(rows, self.noun)} copied from the site library{where} "
            "when the stage was made",
        )
        return len(rows)
