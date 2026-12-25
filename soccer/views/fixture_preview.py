"""The editable fixture preview shared by Generate and the Swiss "Generate round N" pages."""

from dataclasses import dataclass, field

from core.models import Team
from core.web.actions import ActionPlan, manage_teams_fix
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.edits import EditReview, FixtureEdits, build_roster, warnings_for
from soccer.fixtures.generate import review_fixtures
from soccer.fixtures.proposal import load_roster
from soccer.schedule import warnings as registry


@dataclass
class PreviewData:
    review: EditReview
    warnings: list[tuple[str | None, str]] = field(default_factory=list)
    bring_candidates: list = field(default_factory=list)

    @property
    def proposal(self):
        return self.review.proposal

    @property
    def fingerprint(self) -> str:
        return self.proposal.fingerprint()

    @property
    def roster_teams(self):
        return [row.team for row in self.proposal.roster]

    @property
    def bench_rows(self):
        """Every team that played the base roster, with whether it is benched now."""
        benched = {t.pk for t in self.review.benched}
        return [(row.team, row.team.pk in benched) for row in self.review.base_roster]

    def rows(self):
        by_code = {}
        for code, text in self.warnings:
            if code:
                by_code.setdefault(code, []).append(text)
        out = []
        for row in self.proposal.rows():
            row["warnings"] = by_code.get(row["code"], [])
            out.append(row)
        return out

    @property
    def general_warnings(self):
        return [text for code, text in self.warnings if not code]


@dataclass(kw_only=True)
class PreviewedPlan(ActionPlan):
    """A confirm page with the matches it would write; no preview while a precondition fails."""

    preview: PreviewData | None = None

    @property
    def fingerprint(self) -> str:
        return self.preview.fingerprint if self.preview else ""


def fill_confirm_context(exc) -> dict:
    """What ``stage/_fill_confirm.html`` shows for a fill that needs a confirmation."""
    return {
        "lines": [p.line for p in exc.problems],
        "kinds": exc.kinds,
        "level": exc.level,
        "button": "confirm_red" if exc.level == registry.RED else "confirm_blocked",
    }


def build_preview(stage, edits, checks) -> PreviewData | None:
    """Plan ``stage`` with ``edits`` when every check passes so far; failures and warnings land
    on ``checks``."""
    if not checks.passes:
        return None
    try:
        result = review_fixtures(stage, edits)
    except FixtureGenerationError as exc:
        checks.fail("Pairings", exc.messages[0], **manage_teams_fix(stage))
        return None
    for error in result.errors:
        checks.fail("Seat changes", error)
    for notice in result.notices:
        checks.warn("Seat changes", notice)
    warnings = warnings_for(stage, result)
    for _code, text in warnings:
        checks.warn("Check this", text)
    playing = [row.team.pk for row in result.base_roster]
    candidates = Team.objects.filter(league=stage.league).exclude(pk__in=playing).order_by("name")
    return PreviewData(result, warnings, list(candidates))


def edits_and_roster(stage, params, checks) -> tuple[FixtureEdits, list]:
    """The hand edits in the request parameters ``params``, and the stage's teams with them
    applied. Edits that do not fit fail ``checks`` and are left out."""
    base = load_roster(stage)
    try:
        edits = FixtureEdits.from_params(params) if params else FixtureEdits()
        return edits, build_roster(stage, base, edits)[0]
    except FixtureGenerationError as exc:
        checks.fail("Edits", exc.messages[0])
        return FixtureEdits(), base
