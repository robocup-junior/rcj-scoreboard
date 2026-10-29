"""Replay a past CatiGoal event through the scoreboard and compare every step (#385).

Input: the JSON written by ``catigoal_replay_export`` (see ``replay_input``). The replay
creates a tournament with the event's leagues, teams, fields and referees, then walks the
event in CatiGoal's time order. For each step it does what a host would do here:

- Swiss round: *generate* the next round, compare the pairing with CatiGoal's, then put
  CatiGoal's real pairing in place (so the real results can be entered), *auto-place* the
  round, *enter the results*, and compare the standings with CatiGoal's published table.
- Final and third-place match (no semi-finals): a 2-team knockout "Final" auto-seeded
  from the Swiss stage, and a 2-team knockout "Third place" seeded by hand with Swiss
  places 3 and 4 (the scoreboard has no placement-match format yet).
- Round robin: generate, auto-place, enter results, compare the table.

Then it compares each league's final ranking. Every difference is recorded with a cause:
``bug`` (the scoreboard got something wrong), ``rule`` (a different but valid rule),
``unsupported`` (a feature the scoreboard lacks), ``data`` (a CatiGoal data artefact), or
``info`` (scheduling and referees: the scoreboard plans its own day, so these always
differ and are reported for reading only).
"""

from __future__ import annotations

import datetime
import zoneinfo
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import Q

from core.audit import audit_context, created_changes, log_bulk
from core.models import (
    Field,
    League,
    Stage,
    StageEntry,
    Team,
    Tournament,
    TournamentMembership,
)
from soccer import standings
from soccer.catigoal.replay_input import FORMAT
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.fixtures.swiss import _dfs_pair, select_bye
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    FieldAvailability,
    Match,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    SoccerStageConfig,
)
from soccer.scheduling import autoplace_stage
from soccer.services.auto_seed import AutoSeedError, AutoSeedTieAtCut, auto_seed_from_source
from soccer.services.match_writes import (
    SCHEDULED_WITH_TEAMS,
    commit_match_result_cas,
    completion_payload,
    resolve_downstream_placeholders_best_effort,
)

REPLAY_MARKER = "replay_catigoal"
MAX_REFEREES_PER_MATCH = 3  # SoccerStageConfig / ScheduleTemplate limit


class ReplayError(ValueError):
    pass


@dataclass
class Difference:
    league: str
    step: str
    area: str  # pairing / standings / ranking / schedule / referees / format / data
    catigoal: str
    scoreboard: str
    cause: str  # bug / rule / unsupported / data / info
    note: str = ""


@dataclass
class ReplayReport:
    slug: str
    steps: list[str] = field(default_factory=list)
    differences: list[Difference] = field(default_factory=list)
    final_rankings: dict = field(default_factory=dict)
    stopped: dict = field(default_factory=dict)
    # Per league: rounds generated, pairings equal, tables compared, tables in the same order.
    counts: dict = field(default_factory=lambda: defaultdict(Counter))

    def diff(self, *args, **kwargs):
        self.differences.append(Difference(*args, **kwargs))

    def as_dict(self):
        return {
            "slug": self.slug,
            "steps": self.steps,
            "differences": [asdict(d) for d in self.differences],
            "final_rankings": self.final_rankings,
            "stopped": self.stopped,
            "counts": {k: dict(v) for k, v in self.counts.items()},
        }

    def summary_table(self):
        """One row per league: how much of the event matched."""
        rows = [
            "| League | Swiss pairings equal | Tables in CatiGoal's order | Final ranking |",
            "|---|---|---|---|",
        ]
        for abbrev, c in self.counts.items():
            ranking = self.final_rankings.get(abbrev) or {}
            verdict = (
                "no CatiGoal ranking"
                if not ranking.get("catigoal")
                else "same"
                if not c["ranking_off"]
                else f"{c['ranking_off']} place(s) differ"
            )
            pairing = f"{c['pairing_equal']}/{c['rounds']}" if c["rounds"] else "-"
            tables = f"{c['tables_equal']}/{c['tables']}" if c["tables"] else "-"
            rows.append(f"| {abbrev} | {pairing} | {tables} | {verdict} |")
        return "\n".join(rows)

    def markdown_table(self, *, include_info=True):
        rows = [
            "| League | Step | Area | CatiGoal | Scoreboard | Cause | Note |",
            "|---|---|---|---|---|---|---|",
        ]
        for d in self.differences:
            if d.cause == "info" and not include_info:
                continue
            rows.append(
                f"| {d.league} | {d.step} | {d.area} | {d.catigoal} | {d.scoreboard} | "
                f"{d.cause} | {d.note} |"
            )
        return "\n".join(rows)


def scoreboard_abbrev(catigoal_abbrev):
    """League codes here are uppercase letters and digits only."""
    return "".join(c for c in catigoal_abbrev.upper() if c.isalnum())[:10]


def _short_name(name, index):
    digits = "".join(c for c in name if c.isdigit())
    letters = "".join(c for c in name.split("_")[0] if c.isalpha())[:3]
    short = f"{letters}{digits}" if digits else f"{letters}{index}"
    return short[:20]


def _naive(value):
    return datetime.datetime.fromisoformat(value) if value else None


def _mode(values, default):
    counted = Counter(v for v in values if v)
    return counted.most_common(1)[0][0] if counted else default


class _League:
    """Per-league replay state."""

    def __init__(self, spec, league):
        self.spec = spec
        self.league = league
        self.abbrev = spec["abbrev"]
        self.teams: dict[str, Team] = {}
        self.swiss: Stage | None = None
        self.final: Stage | None = None
        self.third: Stage | None = None
        self.rr: dict[int, Stage] = {}
        self.stopped = False
        self.cg_ranking_before: list[str] = []
        self.cg_table_outdated = False
        self.prior_byes: set[int] = set()

    def name(self, team):
        return team.name if team is not None else "-"


class Replay:
    def __init__(self, data, *, slug, actor, region="global", default_country="DE"):
        if data.get("format") != FORMAT:
            raise ReplayError(f"Unknown replay input format {data.get('format')!r}.")
        self.data = data
        self.slug = slug
        self.actor = actor
        self.region = region
        self.default_country = default_country
        self.report = ReplayReport(slug=slug)
        self.tz = zoneinfo.ZoneInfo(data["tournament"]["timezone"])
        self.leagues: dict[str, _League] = {}

    # -- entry point ---------------------------------------------------------------------

    def run(self):
        with audit_context(actor=self.actor, additional_data={REPLAY_MARKER: True}):
            self._setup()
            for _key, label, step in self._timeline():
                self.report.steps.append(label)
                step()
            for lg in self.leagues.values():
                self._final_ranking(lg)
        return self.report

    # -- setup ---------------------------------------------------------------------------

    def _setup(self):
        days = self.data["tournament"]["days"]
        first = datetime.date.fromisoformat(days[0]["date"])
        last = datetime.date.fromisoformat(days[-1]["date"])
        source = self.data["source"]
        self.tournament = Tournament.objects.create(
            name=f"{self.data['tournament']['name']} (replay)",
            slug=self.slug,
            region=self.region,
            start_date=first,
            end_date=last,
            timezone=self.data["tournament"]["timezone"],
            external_ref={REPLAY_MARKER: True, "source": source.get("slug")},
        )
        TournamentMembership.objects.get_or_create(
            user=self.actor, tournament=self.tournament, defaults={"role": "host"}
        )
        all_matches = [m for spec in self.data["leagues"] for m in _league_matches(spec)]
        minutes = _mode((m.get("minutes") for m in all_matches), 40)
        template = self.tournament.schedule_template
        template.default_match_duration = datetime.timedelta(minutes=minutes)
        # CatiGoal slots are back to back: its duration is the whole slot.
        template.break_between_matches = datetime.timedelta(0)
        template.autoplace_enabled = True
        template.save()

        for order, spec in enumerate(self.data["leagues"], start=1):
            league = League.objects.create(
                tournament=self.tournament,
                name=spec["name"],
                abbrev=scoreboard_abbrev(spec["abbrev"]),
                order=order,
                league_type=League.Type.SOCCER,
                points_win=3,
                points_draw=1,
                points_loss=0,
                bye_home_goals=_bye_goals(spec),
            )
            lg = _League(spec, league)
            self.leagues[spec["abbrev"]] = lg
            for team in spec["teams"]:
                lg.teams[team["key"]] = Team.objects.create(
                    league=league,
                    name=team["name"][:120],
                    country=self.default_country,
                    seed=team["seed"],
                    external_ref={REPLAY_MARKER: team["key"]},
                )
            self._stages(lg)

        for index, spec in enumerate(self.data["fields"], start=1):
            pitch = Field.objects.create(
                tournament=self.tournament,
                name=spec["name"],
                short_name=_short_name(spec["name"], index),
            )
            pitch.leagues.set(
                [self.leagues[a].league for a in spec["leagues"] if a in self.leagues]
            )
            for day in days:
                FieldAvailability.objects.create(
                    field=pitch,
                    date=datetime.date.fromisoformat(day["date"]),
                    starts_at=datetime.time.fromisoformat(day["starts"]),
                    ends_at=datetime.time.fromisoformat(day["ends"]),
                )

        self.referees = {}
        for spec in self.data["referees"]:
            ref = Referee.objects.create(
                tournament=self.tournament,
                first_name=spec["first_name"][:100] or "?",
                last_name=spec["last_name"][:100],
                active=True,
            )
            self.referees[spec["key"]] = ref
            for abbrev in spec["leagues"]:
                if abbrev in self.leagues:
                    RefereeLeagueEligibility.objects.create(
                        referee=ref, league=self.leagues[abbrev].league
                    )
            for day in days:
                date = datetime.date.fromisoformat(day["date"])
                RefereeAvailability.objects.create(
                    referee=ref,
                    starts_at=datetime.datetime.combine(
                        date, datetime.time.fromisoformat(day["starts"]), tzinfo=self.tz
                    ),
                    ends_at=datetime.datetime.combine(
                        date, datetime.time.fromisoformat(day["ends"]), tzinfo=self.tz
                    ),
                )

    def _stage(self, lg, *, order, name, stage_type, entries, **config):
        stage = Stage.objects.create(
            league=lg.league,
            order=order,
            name=name,
            league_app="soccer",
            stage_type=stage_type,
            status=Stage.Status.OPEN,
        )
        SoccerStageConfig.objects.create(stage=stage, **config)
        if entries:
            self._set_entries(stage, entries)
        return stage

    def _set_entries(self, stage, teams):
        stage.entries.all().delete()
        created = StageEntry.objects.bulk_create(
            StageEntry(stage=stage, team=team, seed=seed) for seed, team in enumerate(teams, 1)
        )
        log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)

    def _referees_wanted(self, lg, matches, step):
        wanted = _mode((len(m["referees"]) for m in matches if m["away"]), 0)
        if wanted > MAX_REFEREES_PER_MATCH:
            self.report.diff(
                lg.abbrev,
                step,
                "referees",
                f"{wanted} referees per match",
                f"at most {MAX_REFEREES_PER_MATCH} (stage setting limit)",
                "unsupported",
                "Decision 2026-10-29: at most 5 referees per match.",
            )
        return min(wanted, MAX_REFEREES_PER_MATCH)

    def _stages(self, lg):
        seeded = sorted(lg.teams.values(), key=lambda t: (t.seed or 10**6, t.pk))
        order = 1
        for index, spec in enumerate(lg.spec["stages"]):
            if spec["kind"] == "swiss":
                rounds = spec["rounds"]
                lg.swiss = self._stage(
                    lg,
                    order=order,
                    name="Swiss",
                    stage_type=STAGE_TYPE_SWISS,
                    entries=seeded,
                    swiss_rounds=len(rounds),
                    referees_per_match=self._referees_wanted(
                        lg, [m for r in rounds for m in r["matches"]], "setup"
                    ),
                )
                order += 1
            elif spec["kind"] == "final_and_third":
                refs = self._referees_wanted(lg, spec["matches"], spec["name"])
                lg.final = self._stage(
                    lg,
                    order=order,
                    name="Final",
                    stage_type=STAGE_TYPE_SINGLE_ELIM,
                    entries=None,
                    se_bracket_size=2,
                    third_place_match=False,
                    seed_source_stage=lg.swiss,
                    referees_per_match=refs,
                )
                lg.third = self._stage(
                    lg,
                    order=order + 1,
                    name="Third place",
                    stage_type=STAGE_TYPE_SINGLE_ELIM,
                    entries=None,
                    se_bracket_size=2,
                    third_place_match=False,
                    # Seeded by hand from Swiss places 3-4, but still after the Swiss stage.
                    seed_source_stage=lg.swiss,
                    referees_per_match=refs,
                )
                order += 2
                self.report.diff(
                    lg.abbrev,
                    spec["name"],
                    "format",
                    "Final (1st v 2nd) + third-place match (3rd v 4th), no semi-finals",
                    "two 2-team knockout stages; 'Third place' seeded by hand",
                    "unsupported",
                    "No placement-match format; auto-seed only takes the top N. "
                    "Page playoff (#373) is a different format and is not built yet either.",
                )
            else:
                teams = sorted(
                    {lg.teams[t] for m in spec["matches"] for t in (m["home"], m["away"])},
                    key=lambda t: (t.seed or 10**6, t.pk),
                )
                lg.rr[index] = self._stage(
                    lg,
                    order=order,
                    name=spec["name"],
                    stage_type=STAGE_TYPE_ROUND_ROBIN,
                    entries=teams,
                    rr_legs=spec["legs"],
                    referees_per_match=self._referees_wanted(lg, spec["matches"], spec["name"]),
                )
                order += 1

    # -- timeline ------------------------------------------------------------------------

    def _timeline(self):
        events = []
        for lg in self.leagues.values():
            for index, spec in enumerate(lg.spec["stages"]):
                if spec["kind"] == "swiss":
                    for k, rnd in enumerate(spec["rounds"], start=1):
                        events.append(
                            (
                                _first_start(rnd["matches"]),
                                f"{lg.abbrev} {rnd['name']}",
                                _bind(self._swiss_round, lg, spec, k),
                            )
                        )
                elif spec["kind"] == "final_and_third":
                    events.append(
                        (
                            _first_start(spec["matches"]),
                            f"{lg.abbrev} {spec['name']}",
                            _bind(self._final_and_third, lg, spec),
                        )
                    )
                else:
                    events.append(
                        (
                            _first_start(spec["matches"]),
                            f"{lg.abbrev} {spec['name']}",
                            _bind(self._round_robin, lg, spec, index),
                        )
                    )
        events.sort(key=lambda e: (e[0], e[1]))
        return events

    # -- Swiss ---------------------------------------------------------------------------

    def _swiss_round(self, lg, spec, k):
        if lg.stopped:
            return
        rnd = spec["rounds"][k - 1]
        step = rnd["name"]
        stage = lg.swiss
        cg_games = [m for m in rnd["matches"] if m["away"]]
        cg_bye = next((lg.teams[m["home"]] for m in rnd["matches"] if not m["away"]), None)
        cg_pairs = [(lg.teams[m["home"]], lg.teams[m["away"]]) for m in cg_games]
        played_before = {
            frozenset(p)
            for p in Match.objects.filter(
                stage=stage, home_team__isnull=False, away_team__isnull=False
            ).values_list("home_team_id", "away_team_id")
        }
        sb_rank_before = [row.team for row in standings.compute(stage)]
        cg_rank_before = (
            [lg.teams[t] for t in lg.cg_ranking_before]
            if lg.cg_ranking_before
            else sorted(lg.teams.values(), key=lambda t: (t.seed or 10**6, t.pk))
        )

        try:
            round_ = generate_fixtures(stage, actor=self.actor)
        except FixtureGenerationError as exc:
            self.report.diff(lg.abbrev, step, "pairing", "round played", f"refused: {exc}", "bug")
            lg.stopped = True
            self.report.stopped[lg.abbrev] = f"{step}: generation refused"
            return
        generated = list(round_.matches.order_by("sequence"))
        sb_games = [m for m in generated if not m.is_bye]
        sb_bye = next((m for m in generated if m.is_bye), None)
        sb_pairs = {frozenset((m.home_team_id, m.away_team_id)) for m in sb_games}
        want = {frozenset((h.pk, a.pk)) for h, a in cg_pairs}
        bye_same = (sb_bye.home_team_id if sb_bye else None) == (cg_bye.pk if cg_bye else None)

        self.report.counts[lg.abbrev]["rounds"] += 1
        if sb_pairs == want and bye_same:
            self.report.counts[lg.abbrev]["pairing_equal"] += 1
        else:
            pos = {t.pk: i for i, t in enumerate(cg_rank_before, start=1)}
            simulated, sim_bye = _simulate_pairing(cg_rank_before, played_before, lg.prior_byes)
            ranking_explains = simulated == want and (sim_bye == (cg_bye.pk if cg_bye else None))
            same_ranking = [t.pk for t in sb_rank_before] == [t.pk for t in cg_rank_before]
            if ranking_explains and not same_ranking:
                cause, note = (
                    "rule",
                    "Same pairing rule; the ranking it starts from differs (tiebreaks, see the "
                    "standings rows).",
                )
            elif ranking_explains:
                cause, note = "bug", "Same ranking and rule but a different pairing."
            else:
                cause, note = (
                    "rule",
                    "CatiGoal's pairing differs from nearest-rank-first DFS even on CatiGoal's "
                    "own ranking.",
                )
            if lg.cg_table_outdated:
                note += (
                    " CatiGoal paired from a table it later marked outdated (byes then counted"
                    " 0:0, now 10:0)."
                )
            self.report.diff(
                lg.abbrev,
                step,
                "pairing",
                _pairs_text(want, cg_bye.pk if cg_bye else None, pos),
                _pairs_text(sb_pairs, sb_bye.home_team_id if sb_bye else None, pos),
                cause,
                note + " Positions are CatiGoal's ranking before the round.",
            )
            self._apply_pairing(sb_games, sb_bye, cg_pairs, cg_bye)
        if cg_bye is not None:
            lg.prior_byes.add(cg_bye.pk)

        mapping = self._map_matches(
            list(round_.matches.filter(is_bye=False).order_by("sequence")), cg_games, lg
        )
        self._autoplace(lg, stage, step, mapping)
        self._enter_results(lg, step, mapping)
        if lg.stopped:
            return
        self._compare_table(lg, step, standings.compute(stage), rnd["standings"], rnd)
        if rnd["standings"]:
            lg.cg_ranking_before = [r["team"] for r in rnd["standings"]]
            lg.cg_table_outdated = rnd.get("standings_state") == "PUBLISHED_OUTDATED"

    def _apply_pairing(self, sb_games, sb_bye, cg_pairs, cg_bye):
        """Put CatiGoal's pairing on the generated rows (what #375's preview swap will do)."""
        for match, (home, away) in zip(sb_games, cg_pairs, strict=True):
            match.home_team, match.away_team = home, away
        if sb_bye is not None and cg_bye is not None:
            sb_bye.home_team = cg_bye
        with transaction.atomic():
            # Clear first so no team is in two rows of the round in between.
            Match.objects.filter(pk__in=[m.pk for m in sb_games]).update(
                home_team=None, away_team=None
            )
            for match in [*sb_games, *([sb_bye] if sb_bye and cg_bye else [])]:
                match.save()

    def _map_matches(self, sb_matches, cg_matches, lg):
        """``[(scoreboard match, catigoal match)]``: by team pair, in order of occurrence."""
        pool = defaultdict(list)
        for m in sb_matches:
            pool[frozenset((m.home_team_id, m.away_team_id))].append(m)
        mapping = []
        for cg in cg_matches:
            home, away = lg.teams[cg["home"]], lg.teams[cg["away"]]
            candidates = pool.get(frozenset((home.pk, away.pk))) or []
            if not candidates:
                self.report.diff(
                    lg.abbrev, "map", "data", f"match {cg['number']}", "no scoreboard row", "bug"
                )
                continue
            same_side = [m for m in candidates if m.home_team_id == home.pk]
            match = (same_side or candidates)[0]
            candidates.remove(match)
            mapping.append((match, cg))
        return mapping

    # -- knockouts -----------------------------------------------------------------------

    def _final_and_third(self, lg, spec):
        if lg.stopped:
            return
        step = spec["name"]
        rows = standings.compute(lg.swiss)
        try:
            auto_seed_from_source(lg.final, actor=self.actor)
        except AutoSeedTieAtCut as tie:
            self.report.diff(
                lg.abbrev,
                step,
                "seeding",
                "-",
                f"auto-seed asked the host to confirm a tie at the cut ({len(tie.tied_teams)} "
                "teams tied on points, goal difference and head-to-head)",
                "info",
            )
            auto_seed_from_source(lg.final, confirm_cut=tie.snapshot, actor=self.actor)
        except AutoSeedError as exc:
            self.report.diff(lg.abbrev, step, "seeding", "-", f"refused: {exc}", "bug")
            lg.stopped = True
            self.report.stopped[lg.abbrev] = f"{step}: auto-seed refused"
            return
        self._set_entries(lg.third, [r.team for r in rows[2:4]])

        by_label = {m["label"]: m for m in spec["matches"]}
        for stage, label in ((lg.final, "F"), (lg.third, "3RD")):
            cg = by_label[label]
            want = [lg.teams[cg["home"]], lg.teams[cg["away"]]]
            have = [e.team for e in stage.entries.order_by("seed")]
            if {t.pk for t in have} != {t.pk for t in want}:
                pos = {r.team.pk: i for i, r in enumerate(rows, start=1)}
                self.report.diff(
                    lg.abbrev,
                    f"{step} {label}",
                    "seeding",
                    "Swiss places " + " v ".join(str(pos[t.pk]) for t in want),
                    "the scoreboard's Swiss places 1-2 / 3-4 are other teams",
                    "rule",
                    "Follows from the Swiss ranking difference.",
                )
                self._set_entries(stage, want)
            generate_fixtures(stage, actor=self.actor)
        mapping = []
        for stage, label in ((lg.final, "F"), (lg.third, "3RD")):
            mapping += self._map_matches(list(stage.matches.all()), [by_label[label]], lg)
        for stage in (lg.final, lg.third):
            self._autoplace(lg, stage, step, [p for p in mapping if p[0].stage_id == stage.pk])
        self._enter_results(lg, step, mapping)

    # -- round robin ---------------------------------------------------------------------

    def _round_robin(self, lg, spec, index):
        stage = lg.rr[index]
        step = spec["name"]
        generate_fixtures(stage, actor=self.actor)
        mapping = self._map_matches(list(stage.matches.order_by("sequence")), spec["matches"], lg)
        self._autoplace(lg, stage, step, mapping)
        self._enter_results(lg, step, mapping)
        if spec.get("byes_dropped"):
            self.report.diff(
                lg.abbrev,
                step,
                "format",
                f"{spec['byes_dropped']} bye rows (no result, no points)",
                "no bye rows in a round robin",
                "data",
                "Same standings either way.",
            )
        self._compare_table(lg, step, standings.compute(stage), spec["standings"], spec)

    # -- shared steps --------------------------------------------------------------------

    def _autoplace(self, lg, stage, step, mapping):
        try:
            report = autoplace_stage(stage, mode="fill", actor=self.actor)
        except ValueError as exc:
            self.report.diff(lg.abbrev, step, "schedule", "-", f"auto-place refused: {exc}", "bug")
            return
        cg_starts = [_naive(cg["start"]) for _m, cg in mapping if cg["start"]]
        placed = [p.start.astimezone(self.tz).replace(tzinfo=None) for p in report.placed]
        if report.unplaced:
            reasons = Counter(u.reason.value for u in report.unplaced)
            self.report.diff(
                lg.abbrev,
                step,
                "schedule",
                f"{len(mapping)} matches played",
                f"{len(report.unplaced)} not placed ({dict(reasons)})",
                "info",
            )
        if placed and cg_starts:
            self.report.diff(
                lg.abbrev,
                step,
                "schedule",
                _window(cg_starts),
                _window(placed),
                "info",
                "Auto-place takes the earliest free minute; it has no round windows (#388).",
            )
        refs_cg = Counter(len(cg["referees"]) for _m, cg in mapping)
        refs_sb = Counter(len(p.assignments) for p in report.placed)
        if refs_cg != refs_sb:
            self.report.diff(
                lg.abbrev,
                step,
                "referees",
                _counter_text(refs_cg),
                _counter_text(refs_sb),
                "info",
                "referees per match: count x matches",
            )
        self._check_round_order(lg, stage, step, report)

    def _check_round_order(self, lg, stage, step, report):
        """A team's new match should not start before its earlier rounds' matches end."""
        if stage.stage_type != STAGE_TYPE_SWISS:
            return
        bad = 0
        for p in report.placed:
            earlier = Match.objects.filter(
                stage=stage,
                stage_round__index__lt=p.match.stage_round.index,
                scheduled_start__gte=p.start,
                is_bye=False,
            ).filter(_q_team(p.match.home_team_id) | _q_team(p.match.away_team_id))
            if earlier.exists():
                bad += 1
        if bad:
            self.report.diff(
                lg.abbrev,
                step,
                "schedule",
                "rounds in order",
                f"{bad} match(es) placed before the same team's previous-round match",
                "bug",
                "Auto-place only avoids overlaps, not the round order.",
            )

    def _enter_results(self, lg, step, mapping):
        for match, cg in mapping:
            if cg["home_goals"] is None or cg["away_goals"] is None:
                self.report.diff(
                    lg.abbrev, step, "data", "no result published", "replay stops here", "data"
                )
                lg.stopped = True
                self.report.stopped[lg.abbrev] = f"{step}: no CatiGoal result"
                return
            match.refresh_from_db()
            if match.home_team_id == lg.teams[cg["home"]].pk:
                home_goals, away_goals = cg["home_goals"], cg["away_goals"]
            else:
                home_goals, away_goals = cg["away_goals"], cg["home_goals"]
            payload = completion_payload(match, home_goals, away_goals, "", self.actor)
            if not commit_match_result_cas(
                match=match,
                payload=payload,
                submitted_version=match.version,
                actor=self.actor,
                extra_filters=SCHEDULED_WITH_TEAMS,
            ):
                self.report.diff(
                    lg.abbrev, step, "result", "result entered", "result write refused", "bug"
                )
                continue
            resolve_downstream_placeholders_best_effort(
                match, actor=self.actor, expected_feeder_version=match.version
            )

    def _compare_table(self, lg, step, rows, cg_rows, spec):
        if not cg_rows:
            return
        outdated = spec.get("standings_state") == "PUBLISHED_OUTDATED"
        by_team = {r.team.pk: (i, r) for i, r in enumerate(rows, start=1)}
        tie_size = Counter(r["rank"] for r in cg_rows)
        stats_off, rank_off = [], []
        for cg in cg_rows:
            team = lg.teams[cg["team"]]
            position, row = by_team[team.pk]
            ours = (row.played, row.won, row.drawn, row.lost, row.points)
            theirs = (cg["played"], cg["won"], cg["drawn"], cg["lost"], cg["points"])
            goals_ours = (row.goals_for, row.goals_against)
            goals_theirs = (cg["goals_for"], cg["goals_against"])
            if ours != theirs or goals_ours != goals_theirs:
                stats_off.append((team, theirs + goals_theirs, ours + goals_ours))
            low, high = cg["rank"], cg["rank"] + tie_size[cg["rank"]] - 1
            if not low <= position <= high:
                rank_off.append((cg, position, row))
        self.report.counts[lg.abbrev]["tables"] += 1
        if not rank_off:
            self.report.counts[lg.abbrev]["tables_equal"] += 1
        if stats_off:
            sample = stats_off[0]
            self.report.diff(
                lg.abbrev,
                step,
                "standings",
                f"{len(stats_off)} team(s) differ, e.g. P/W/D/L/Pts/GF/GA {_t(sample[1])}",
                f"{_t(sample[2])}",
                "data" if outdated else "bug",
                "CatiGoal marks this table outdated (published before later corrections, "
                "e.g. byes re-scored 10:0)."
                if outdated
                else "",
            )
        if rank_off:
            causes = Counter(_rank_cause(cg, row, cg_rows) for cg, _p, row in rank_off)
            cause_text = "; ".join(f"{n}x {c}" for c, n in causes.items())
            self.report.diff(
                lg.abbrev,
                step,
                "standings",
                "places " + ", ".join(str(cg["rank"]) for cg, _p, _r in rank_off),
                "places " + ", ".join(str(p) for _cg, p, _r in rank_off),
                "data" if outdated and stats_off else "rule",
                cause_text,
            )

    def _final_ranking(self, lg):
        cg = lg.spec.get("final_ranking")
        self.report.counts[lg.abbrev]["ranking_off"] += 0
        if lg.stopped:
            return
        ranked: list[Team] = []
        if lg.final is not None:
            for stage in (lg.final, lg.third):
                match = stage.matches.filter(status=Match.Status.COMPLETED).first()
                if match is None:
                    return
                home_won = match.home_goals > match.away_goals
                ranked += (
                    [match.home_team, match.away_team]
                    if home_won
                    else [match.away_team, match.home_team]
                )
        last = lg.swiss or (list(lg.rr.values())[-1] if lg.rr else None)
        if last is not None:
            ranked += [r.team for r in standings.compute(last) if r.team not in ranked]
        ours = [t.external_ref[REPLAY_MARKER] for t in ranked]
        self.report.final_rankings[lg.abbrev] = {
            "catigoal": cg,
            "scoreboard": ours,
        }
        if not cg:
            return
        tie_size = Counter(r["rank"] for r in cg)
        off = []
        for r in cg:
            position = ours.index(r["team"]) + 1
            if not r["rank"] <= position <= r["rank"] + tie_size[r["rank"]] - 1:
                off.append((r["rank"], position))
        shared = sum(1 for n in tie_size.values() if n > 1)
        self.report.counts[lg.abbrev]["ranking_off"] = len(off)
        outdated = lg.spec.get("final_ranking_outdated")
        if off:
            self.report.diff(
                lg.abbrev,
                "final ranking",
                "ranking",
                "places " + ", ".join(str(a) for a, _ in off),
                "places " + ", ".join(str(b) for _, b in off),
                "data" if outdated else "rule",
                "CatiGoal's last table is marked outdated (published before all results)."
                if outdated
                else "Tiebreak differences (see the standings rows).",
            )
        if shared:
            self.report.diff(
                lg.abbrev,
                "final ranking",
                "ranking",
                f"{shared} shared place(s) (equal points and goal difference)",
                "always a strict order (head-to-head, then start number / seed / id)",
                "rule",
            )


def _q_team(team_id):
    return Q(home_team_id=team_id) | Q(away_team_id=team_id)


def _bind(fn, *args):
    return lambda: fn(*args)


def _first_start(matches):
    starts = [m["start"] for m in matches if m.get("start")]
    return min(starts) if starts else "9999"


def _league_matches(spec):
    for stage in spec["stages"]:
        if stage["kind"] == "swiss":
            for rnd in stage["rounds"]:
                yield from rnd["matches"]
        else:
            yield from stage["matches"]


def _bye_goals(spec):
    for m in _league_matches(spec):
        if m["away"] is None and m.get("home_goals"):
            return m["home_goals"]
    return 10


def _simulate_pairing(ranked, played_pairs, prior_byes):
    """The scoreboard's Swiss rule applied to an arbitrary ranking (no database)."""
    bye = None
    teams = list(ranked)
    if len(teams) % 2:
        bye = select_bye(teams, prior_bye_team_ids=prior_byes)
        teams = [t for t in teams if t is not bye]
    pairing = _dfs_pair(teams, played_pairs) or []
    return {frozenset((a.pk, b.pk)) for a, b in pairing}, (bye.pk if bye else None)


def _pairs_text(pairs, bye, pos):
    parts = sorted(
        (sorted(pos.get(t, 99) for t in pair) for pair in pairs), key=lambda p: (p[0], p[1])
    )
    text = " ".join(f"{a}-{b}" for a, b in parts)
    return text + (f" bye {pos.get(bye, '?')}" if bye else "")


def _window(starts):
    first, last = min(starts), max(starts)
    if first.date() == last.date():
        return f"{first:%a %H:%M}-{last:%H:%M}"
    return f"{first:%a %H:%M}-{last:%a %H:%M}"


def _counter_text(counter):
    return ", ".join(f"{k}x{v}" for k, v in sorted(counter.items()))


def _t(values):
    return "/".join(str(v) for v in values)


def _rank_cause(cg, row, cg_rows):
    """Why a team sits outside its CatiGoal place: which tiebreak decided it."""
    same = [
        r
        for r in cg_rows
        if (r["points"], r["goals_for"] - r["goals_against"])
        == (
            cg["points"],
            cg["goals_for"] - cg["goals_against"],
        )
    ]
    if len(same) <= 1:
        return "different points or goal difference"
    if len({r["rank"] for r in same}) > 1:
        return "CatiGoal breaks equal points+GD by goals scored; scoreboard by head-to-head"
    return "CatiGoal shares the place; scoreboard orders by head-to-head/start number"
