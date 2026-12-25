"""The CP-SAT model of the referee planner: plain data in, plain data out.

No database here, so tests build small instances by hand. :func:`plan` takes a
:class:`PlanInput` (matches, referees, the pairs a referee may take, what is fixed) and
returns a :class:`PlanResult`.

Hard rules: a referee on one match at a time; at most ``max_refs`` per match; only the
``allowed`` pairs (eligible, available, no conflict) plus the ``kept`` rows, which stay
whatever the rules say (pinned rows, and in "Fill gaps" every existing row).

Soft goals, all weighted (a bigger weight matters more):

- coverage: every match gets its minimum. A slack variable carries a huge weight, so a plan
  always exists and an understaffed match is placed and reported ("the show must go on");
- an experienced referee on every match;
- experience goes to the important matches: a reward by importance times the referee's
  grade above the field's average, and a composition ranking
  {very experienced + experienced + newcomer} > {2 experienced + newcomer} >
  {1 experienced + 3 newcomers}, rewarded by importance;
- an even match count for everyone (scaled only by how many matches each can take);
- a free slot inside each lunch window, and no long runs of back-to-back matches;
- league wishes: a referee who can referee a league but did not say they want it costs a
  little (``preference``), so "wants" are used first and "can" fills the gaps;
- stability: an unpinned existing assignment is kept unless moving it pays.
"""

from __future__ import annotations

import datetime
import time
from collections import defaultdict
from dataclasses import dataclass, field, fields
from decimal import Decimal
from itertools import pairwise

SEED = 1
LUNCH_GAP = datetime.timedelta(minutes=30)
MAX_RUN = 5  # longest run of back-to-back matches the penalty tells apart

ROLE_MAIN, ROLE_ASSISTANT = "main", "assistant"


@dataclass(frozen=True)
class PMatch:
    id: int
    start: datetime.datetime
    end: datetime.datetime
    importance: float = 0.0
    min_refs: int = 1
    max_refs: int = 2
    league_id: int | None = None


@dataclass(frozen=True)
class PRef:
    id: int
    grade: Decimal | None = None


@dataclass(frozen=True)
class LunchWindow:
    start: datetime.datetime
    end: datetime.datetime
    league_id: int | None = None  # None: every league


@dataclass(frozen=True)
class Weights:
    coverage: int = 1_000_000
    experienced: int = 1_000
    importance_grade: int = 100
    importance_extra: int = 50
    composition: int = 300
    workload: int = 200
    lunch: int = 50
    long_run: int = 30
    stability: int = 10
    preference: int = 100
    experienced_threshold: Decimal = Decimal("3.0")
    very_experienced_threshold: Decimal = Decimal("4.0")

    @classmethod
    def of(cls, settings) -> Weights:
        """The host's ``RefereePlanSettings``: a weight is stored there as ``w_<name>``."""
        names = [f.name for f in fields(cls)]
        return cls(
            **{n: getattr(settings, n if n.endswith("_threshold") else f"w_{n}") for n in names}
        )


@dataclass
class PlanInput:
    matches: list[PMatch]
    referees: list[PRef]
    allowed: set[tuple[int, int]]  # (referee id, match id) the rules permit
    kept: dict[tuple[int, int], str] = field(default_factory=dict)  # pair -> role, forced to 1
    # Existing pairs a re-plan may move -> their role.
    roles: dict[tuple[int, int], str] = field(default_factory=dict)
    # Allowed pairs the referee can take but did not say they want; each costs ``preference``.
    unwanted: set[tuple[int, int]] = field(default_factory=set)
    fixed_busy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = field(
        default_factory=dict
    )
    fixed_count: dict[int, int] = field(default_factory=dict)  # matches outside the scope
    lunch: list[LunchWindow] = field(default_factory=list)
    weights: Weights = field(default_factory=Weights)
    # Total wall-clock budget for the whole call (model build plus solve), in seconds.
    time_limit: float = 10.0
    # A work-based bound instead of the clock: the same input stops at the same point whatever
    # the machine's load. Tests use it (with one worker) so results never depend on timing.
    deterministic_limit: float | None = None
    workers: int = 4
    seed: int = SEED


@dataclass
class PlanResult:
    status: str  # OPTIMAL, FEASIBLE, UNKNOWN, INFEASIBLE, ...
    assignments: dict[int, list[tuple[int, str]]]  # match id -> [(referee id, role)]
    understaffed: list[tuple[int, int, int]]  # (match id, assigned, required)
    counts: dict[int, int]  # referee id -> matches in this plan (scope only)

    @property
    def found(self) -> bool:
        return self.status in ("OPTIMAL", "FEASIBLE")


def _grade10(ref: PRef) -> int:
    return 0 if ref.grade is None else int(ref.grade * 10)


def _overlap(a_start, a_end, b_start, b_end) -> bool:
    return a_start < b_end and b_start < a_end


def plan(data: PlanInput) -> PlanResult:
    from ortools.sat.python import cp_model

    started = time.monotonic()
    w = data.weights
    model = cp_model.CpModel()
    matches = {m.id: m for m in data.matches}
    refs = {r.id: r for r in data.referees}
    pairs = {(r, m) for (r, m) in data.allowed | set(data.kept) if r in refs and m in matches}
    x = {pair: model.NewBoolVar(f"x_{pair[0]}_{pair[1]}") for pair in sorted(pairs)}
    by_match = defaultdict(list)
    by_ref = defaultdict(list)
    for r, m in sorted(pairs):
        by_match[m].append(r)
        by_ref[r].append(m)

    forced = {pair for pair in data.kept if pair in x}
    for pair in forced:
        model.Add(x[pair] == 1)

    # --- one match at a time: at every start, a referee covers at most one match ---------
    for r, ms in by_ref.items():
        busy = data.fixed_busy.get(r, [])
        points = sorted({matches[m].start for m in ms})
        for t in points:
            covering = [m for m in ms if matches[m].start <= t < matches[m].end]
            fixed = sum(1 for s, e in busy if s <= t < e)
            sure = sum(1 for m in covering if (r, m) in forced)
            free = [m for m in covering if (r, m) not in forced]
            if free:
                model.Add(sum(x[r, m] for m in free) <= max(0, 1 - fixed - sure))

    # A match that overlaps something the referee does outside this plan cannot be theirs.
    for (r, m), var in x.items():
        if (r, m) not in forced and any(
            _overlap(matches[m].start, matches[m].end, s, e) for s, e in data.fixed_busy.get(r, [])
        ):
            model.Add(var == 0)

    # --- staffing -------------------------------------------------------------------------
    objective = []  # (coefficient, expression); maximised

    def reward(coefficient, term):
        if coefficient:
            objective.append((coefficient, term))

    exp_thr = int(w.experienced_threshold * 10)
    vexp_thr = int(w.very_experienced_threshold * 10)
    # 2: very experienced, 1: experienced, 0: a newcomer (or not assessed).
    klass = {
        r.id: 0
        if r.grade is None
        else 2
        if _grade10(r) >= vexp_thr
        else int(_grade10(r) >= exp_thr)
        for r in refs.values()
    }
    all_grades = [_grade10(r) for r in refs.values() if r.id in by_ref]
    mean_grade = sum(all_grades) / len(all_grades) if all_grades else 0

    for m in matches.values():
        cands = by_match.get(m.id, [])
        n = sum(x[r, m.id] for r in cands) if cands else 0
        if cands:
            forced_here = sum(1 for r in cands if (r, m.id) in forced)
            model.Add(n <= max(m.max_refs, m.min_refs, forced_here))
        slack = model.NewIntVar(0, m.min_refs, f"slack_{m.id}")
        model.Add(n + slack >= m.min_refs)
        reward(-w.coverage, slack)
        if not cands:
            continue
        imp = max(0.0, min(1.0, m.importance))

        # An experienced referee on the match.
        if m.min_refs >= 1:
            has_exp = model.NewBoolVar(f"exp_{m.id}")
            ex_refs = [x[r, m.id] for r in cands if klass[r] >= 1]
            model.Add(has_exp <= sum(ex_refs) if ex_refs else has_exp == 0)
            reward(w.experienced, has_exp)

        # Experience goes to the important matches (grades centred on the field's mean, so
        # staffing a match is never rewarded just for being staffed).
        for r in cands:
            above = _grade10(refs[r]) - mean_grade
            reward(round(w.importance_grade * imp * above / 10), x[r, m.id])

        # More referees where it matters, up to the maximum.
        extra = model.NewIntVar(0, 5, f"extra_{m.id}")
        model.Add(extra <= n - m.min_refs + slack)
        reward(round(w.importance_extra * imp), extra)

        # Composition ranking.
        very = sum(x[r, m.id] for r in cands if klass[r] == 2)
        exp = sum(x[r, m.id] for r in cands if klass[r] >= 1)
        new = sum(x[r, m.id] for r in cands if klass[r] == 0)
        c3, c2, c1 = (model.NewBoolVar(f"c{k}_{m.id}") for k in (3, 2, 1))
        for value, flag, needs in (
            (3, c3, ((very, 1), (exp, 2), (new, 1))),
            (2, c2, ((exp, 2), (new, 1))),
            (1, c1, ((exp, 1), (new, 3))),
        ):
            for count, least in needs:
                if isinstance(count, int):  # no referee of that class can take the match
                    model.Add(flag == 0)
                else:
                    model.Add(count >= least).OnlyEnforceIf(flag)
            reward(round(w.composition * imp * value), flag)

    # --- even match counts ------------------------------------------------------------------
    capacity = {r: len(ms) + data.fixed_count.get(r, 0) for r, ms in by_ref.items()}
    total_cap = sum(capacity.values())
    total_need = sum(m.min_refs for m in matches.values()) + sum(data.fixed_count.values())
    for r, ms in by_ref.items():
        target = round(total_need * capacity[r] / total_cap) if total_cap else 0
        count = sum(x[r, m] for m in ms) + data.fixed_count.get(r, 0)
        dev = model.NewIntVar(0, capacity[r] + target, f"dev_{r}")
        model.AddAbsEquality(dev, count - target)
        beyond = model.NewIntVar(0, capacity[r] + target, f"beyond_{r}")
        model.Add(beyond >= dev - 1)
        reward(-w.workload, dev)
        reward(-2 * w.workload, beyond)

    # --- stability; of the leagues a referee takes "can" costs a little, "wants" nothing -----
    for wishes, weight in ((data.roles, w.stability), (sorted(data.unwanted), -w.preference)):
        for pair in wishes:
            if pair in x and pair not in forced:
                reward(weight, x[pair])

    # --- no long runs ---------------------------------------------------------------------------
    points = sorted({m.start for m in matches.values()})
    longest = max((m.end - m.start for m in matches.values()), default=datetime.timedelta(0))
    for r, ms in by_ref.items():
        busy = data.fixed_busy.get(r, [])
        spans = [(matches[m].start, matches[m].end, x[r, m]) for m in ms]

        def busy_at(t, spans=spans, busy=busy):
            terms = [var for s, e, var in spans if s <= t < e]
            fixed = 1 if any(s <= t < e for s, e in busy) else 0
            return sum(terms) + fixed if terms or fixed else 0

        for i in range(len(points)):
            for length in range(3, MAX_RUN + 1):
                window = points[i : i + length]
                if len(window) < length or window[0].date() != window[-1].date():
                    break
                if any(b - a > longest for a, b in pairwise(window)):
                    break
                expressions = [busy_at(t) for t in window]
                if any(isinstance(e, int) and e == 0 for e in expressions):
                    continue
                run = model.NewBoolVar(f"run_{r}_{i}_{length}")
                model.Add(sum(expressions) - (length - 1) <= run)
                reward(-w.long_run * (length - 2) ** 2, run)

    # --- lunch ----------------------------------------------------------------------------------
    for window_index, window in enumerate(data.lunch):
        gap = min(LUNCH_GAP, window.end - window.start)
        in_window = {
            m.id
            for m in matches.values()
            if _overlap(m.start, m.end, window.start, window.end)
            and window.league_id in (None, m.league_id)
        }
        starts = {window.start} | {
            m.end for m in matches.values() if window.start < m.end <= window.end - gap
        }
        for r, ms in by_ref.items():
            if in_window.isdisjoint(ms):
                continue
            busy = data.fixed_busy.get(r, [])
            options = []
            for t in sorted(starts):
                if t + gap > window.end or any(_overlap(s, e, t, t + gap) for s, e in busy):
                    continue
                touching = [m for m in ms if _overlap(matches[m].start, matches[m].end, t, t + gap)]
                if any((r, m) in forced for m in touching):
                    continue
                free = model.NewBoolVar(f"free_{r}_{window_index}_{int(t.timestamp())}")
                for m in touching:
                    model.Add(free + x[r, m] <= 1)
                options.append(free)
            if not options:
                continue
            lunch = model.NewBoolVar(f"lunch_{r}_{window_index}")
            model.Add(lunch <= sum(options))
            reward(w.lunch, lunch)

    model.Maximize(sum(coefficient * term for coefficient, term in objective))

    solver = cp_model.CpSolver()
    # The budget covers building the model too, so a request never outlives its cap.
    solver.parameters.max_time_in_seconds = max(1.0, data.time_limit - (time.monotonic() - started))
    if data.deterministic_limit is not None:
        solver.parameters.max_deterministic_time = data.deterministic_limit
    solver.parameters.random_seed = data.seed
    solver.parameters.num_workers = max(1, data.workers)
    status = solver.Solve(model)
    name = solver.StatusName(status)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return PlanResult(name, {}, [], {})

    chosen = defaultdict(list)
    for (r, m), var in x.items():
        if solver.Value(var):
            chosen[m].append(r)
    known = {**data.roles, **data.kept}
    assignments = {}
    understaffed = []
    counts = defaultdict(int)
    for m in matches.values():
        members = chosen[m.id]
        for r in members:
            counts[r] += 1
        new_members = [r for r in members if (r, m.id) not in known]
        lead = None
        if new_members and not any(known.get((r, m.id)) == ROLE_MAIN for r in members):
            lead = max(new_members, key=lambda r: (_grade10(refs[r]), -r))
        assignments[m.id] = [
            (r, known.get((r, m.id), ROLE_MAIN if r == lead else ROLE_ASSISTANT)) for r in members
        ]
        if len(members) < m.min_refs:
            understaffed.append((m.id, len(members), m.min_refs))
    return PlanResult(name, assignments, understaffed, dict(counts))
