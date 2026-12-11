"""The editable fixture preview shared by Generate and the Swiss "Generate round N" pages."""

from dataclasses import dataclass, field

from core.models import Team
from core.web.actions import manage_teams_fix
from soccer.fixtures import FixtureEdits, FixtureGenerationError, first_message_of, review_fixtures
from soccer.fixtures.edits import EditReview, build_roster, warnings_for
from soccer.fixtures.proposal import load_roster
from soccer.schedule import warnings as registry


@dataclass
class PreviewData:
    review: EditReview
    warnings: list[tuple[str | None, str]] = field(default_factory=list)
    base_roster: list = field(default_factory=list)
    bring_candidates: list = field(default_factory=list)
    edits: FixtureEdits = field(default_factory=FixtureEdits)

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
        return [(row.team, row.team.pk in benched) for row in self.base_roster]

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


def confirmed_kinds(post):
    """The kinds the host confirmed on a generate page (empty: none, so checks are on)."""
    return registry.confirmed_from_post(post)


def fill_confirm_context(exc) -> dict:
    """What ``stage/_fill_confirm.html`` shows for a fill that needs a confirmation."""
    return {
        "lines": [p.line for p in exc.problems],
        "kinds": exc.kinds,
        "level": exc.level,
        "button": "confirm_red" if exc.level == registry.RED else "confirm_blocked",
    }


def parse_edits(params):
    """``(FixtureEdits, error message or "")`` from request parameters."""
    try:
        return FixtureEdits.from_params(params), ""
    except FixtureGenerationError as exc:
        return FixtureEdits(), first_message_of(exc)


def build_preview(stage, edits, checks, *, regenerate=False) -> PreviewData | None:
    """Plan ``stage`` with ``edits``; failures and warnings land on ``checks``.

    ``regenerate``: the latest Swiss round paired again instead of the next one.
    """
    base_roster = load_roster(stage)
    try:
        result = review_fixtures(stage, edits, regenerate=regenerate)
    except FixtureGenerationError as exc:
        checks.fail("Pairings", first_message_of(exc), **manage_teams_fix(stage))
        return None
    for error in result.errors:
        checks.fail("Seat changes", error)
    for notice in result.notices:
        checks.warn("Seat changes", notice)
    warnings = warnings_for(stage, result)
    for _code, text in warnings:
        checks.warn("Check this", text)
    playing = {row.team.pk for row in base_roster}
    brought = {t.pk for t in result.brought}
    candidates = [
        team
        for team in Team.objects.filter(league=stage.league).order_by("name")
        if team.pk not in playing or team.pk in brought
    ]
    return PreviewData(result, warnings, base_roster, candidates, edits)


def roster_for_checks(stage, edits):
    """``(roster rows, error message)`` for the preconditions: the DB roster with edits applied."""
    base = load_roster(stage)
    try:
        roster, _benched, _brought = build_roster(stage, base, edits)
    except FixtureGenerationError as exc:
        return base, first_message_of(exc)
    return roster, ""
