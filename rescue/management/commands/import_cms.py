"""Import a CMS Rescue competition (Line + Maze only) into an existing
scoreboard Tournament.

Source of truth for every field mapping below is ``rcj-rescue-cms-1``
(the *current*, 2026-maintained CMS repo -- NOT the stale
``rcj-rescue-cms-migration`` snapshot):

- ``models/competition.js`` -- ``competitionSchema`` (``leagues[]``),
  ``roundSchema``, ``teamSchema``, ``fieldSchema``.
- ``models/lineMap.js`` / ``models/mazeMap.js`` -- map geometry; Line
  tiles' ``tileType`` references are resolved from the ``tiletypes``
  collection (``tileTypeSchema``).
- ``models/lineRun.js`` / ``models/mazeRun.js`` -- run scoring.
- ``leagues.json`` -- the CMS league-id -> {type, display name} table.

This command is read-only against Mongo (never writes back). It writes
``core.Tournament`` (provenance stamp only), ``core.League`` (new leagues
only, provisioned through ``rescue.league_provisioning.provision_rescue_league``
exactly like a hand-created league, so they get ``rescue.RescueLeagueConfig``
plus the Main competition stage), ``core.Team``,
``rescue.RescueRound``, ``core.Field`` (rescue fields), ``rescue.RescueMap``,
``rescue.RescueRun`` and ``rescue.RescueRankingConfig``. An existing
same-name league is reused only if it is already a Rescue league of the
same subleague; it is never converted or renamed, and its stages are
never retyped.

Scope: a source Competition's ``leagues[]`` may include Rescue Line,
Rescue Line Entry, Rescue Maze, Rescue Maze Entry, and Rescue Simulation
(Erebus). Only the first four are imported: this command's team/run
import does not cover Simulation (``simruns``). Simulation leagues --
and every whole CMS collection this command does not import (documents,
surveys, mail, reservations, short URLs, technical challenges, signage,
CMS user accounts) -- are skipped and named in the final summary, never
silently dropped.

Usage::

    python manage.py import_cms --mongo-uri mongodb://host/db \\
        --competition-id <ObjectId hex> --tournament-slug <slug> \\
        [--dry-run] [--strict]

The target Tournament must already exist (``--tournament-slug`` looks it
up; it is never created here -- the CMS ``Competition`` document has no
region/start_date/end_date/timezone, which scoreboard's Tournament
requires and only a human can sensibly choose). On success the
Tournament is stamped with ``external_ref["cms_competition_id"]`` so a
tournament can only ever be linked to one source competition. An archived
Tournament is read-only and refused.

``--dry-run`` runs the entire import inside a savepoint and rolls it
back at the end, after printing the summary that WOULD have been
committed. ``--strict`` turns any single row-level mapping failure (an
unresolved ObjectId reference, a cross-model validation error, a unique
constraint clash, an existing league that is not the expected Rescue
subleague) into a hard abort instead of the default
skip-and-report-in-the-summary behaviour.
"""

import re
from collections import Counter
from dataclasses import dataclass, field

import pymongo
from bson import ObjectId
from bson.errors import InvalidId
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.db.models import Max
from django_countries import countries
from pymongo.errors import ConfigurationError, PyMongoError

from core.activity.audit import import_context
from core.archive import TournamentArchived, lock_tournament
from core.models import Field, League, Stage, Team, Tournament
from core.regions import region_for_country
from rescue.constants import RESCUE_APP_LABEL
from rescue.forms import normalize_line_map_definition, normalize_maze_map_definition
from rescue.league_provisioning import (
    MAIN_STAGE_NAME,
    SUBLEAGUE_STAGE_TYPES,
    provision_rescue_league,
)
from rescue.models import (
    RescueLeagueConfig,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)

# CMS league id -> (RescueLeagueConfig.Subleague, display name). Source of
# truth: rcj-rescue-cms-1/leagues.json (2026 ruleset). The subleague is the
# same one a host would pick by hand on LeagueCreateView, so the import and
# manual creation paths share one idea of what a Rescue league "is"; the
# Main competition stage type follows from it via SUBLEAGUE_STAGE_TYPES.
# "Erebus" (Rescue Simulation) is deliberately absent: scoreboard's rescue
# app has a Simulation run/schedule/ranking path, but this command's
# team/run import (simruns/teams collections) was never extended to it.
# Simulation leagues/teams/runs are skipped and reported, never imported.
_CMS_LEAGUE_INFO = {
    "Line": (RescueLeagueConfig.Subleague.LINE, "Rescue Line"),
    "LineNL": (RescueLeagueConfig.Subleague.LINE_ENTRY, "Rescue Line Entry"),
    "Maze": (RescueLeagueConfig.Subleague.MAZE, "Rescue Maze"),
    "MazeNL": (RescueLeagueConfig.Subleague.MAZE_ENTRY, "Rescue Maze Entry"),
}

# CMS ranking modes that are a way of counting runs. A league using another mode is
# skipped-and-reported at the ranking-config level only; its league/stage/teams/maps/runs still
# import normally.
_CMS_COUNT_MODES = {
    "SUM_OF_BEST_N_GAMES": RescueRankingConfig.Counting.SUM,
    "MEAN_OF_NORMALIZED_BEST_N_GAMES": RescueRankingConfig.Counting.MEAN,
}

# Whole Mongo collections this command never queries -- either nothing on
# the scoreboard side represents them, or the scoreboard feature exists
# but this command does not import into it. Printed verbatim in every
# run's summary so an operator always sees what was left behind, per the
# "never silently drop a collection" requirement.
_SKIPPED_COLLECTIONS = {
    "signages": "Signage/sponsor-board config -- no scoreboard-side model.",
    "technicalchallenges": "Technical Challenge scores -- not imported into rescue.technical_challenge.RescueTechnicalChallengeScore; add the league's Technical Challenge stage and enter them in scoreboard.",
    "reviews": "Document review/reviewer assignments -- not imported; set reviewers up in Documents.",
    "surveys": "Survey/questionnaire definitions -- the scoreboard has no surveys; a document covers them.",
    "surveyanswers": "Survey answers -- see 'surveys' above.",
    "mails": "Outbound CMS mail log -- superseded by core.mail.models, not backfilled.",
    "mailauths": "CMS mail-auth tokens -- not applicable to scoreboard's auth model.",
    "shorturls": "CMS short-link redirects -- not backfilled into core.shorturl.",
    "reservations": "Equipment/table reservation bookings -- the scoreboard has no reservations.",
    "simruns": "Rescue Simulation (Erebus) runs -- scoreboard supports Simulation stages, but this command does not import Simulation leagues/runs.",
    "users": "CMS operator accounts/passwords -- not imported; grant scoreboard access via TournamentMembership.",
}


def get_mongo_client(uri):
    """Construct the real ``pymongo.MongoClient`` for ``uri``.

    Kept as a bare module-level function (not inlined in ``handle``) so
    tests can monkeypatch ``rescue.management.commands.import_cms.get_mongo_client``
    to return a ``mongomock.MongoClient`` instead -- there is no live
    Mongo available in this environment/CI.
    """
    return pymongo.MongoClient(uri)


@dataclass
class ImportStats:
    """Accumulates everything the final summary prints.

    ``skipped``/``skip_notes`` are for *intentional, expected* omissions
    (an unsupported league type, an unsupported ranking mode) -- never
    affected by ``--strict``, always reported. ``failures`` are *data
    problems* on individual rows (an unresolved ObjectId reference, a
    cross-model validation error) -- gated by ``--strict`` via
    ``_handle_row_error``.
    """

    created: Counter = field(default_factory=Counter)
    updated: Counter = field(default_factory=Counter)
    skipped: Counter = field(default_factory=Counter)
    skip_notes: list = field(default_factory=list)
    failures: list = field(default_factory=list)


def _handle_row_error(stats, strict, entity, message):
    if strict:
        raise CommandError(f"[{entity}] {message}")
    stats.failures.append(f"[{entity}] {message}")


def _record_skip(stats, entity, message):
    stats.skipped[entity] += 1
    stats.skip_notes.append(f"[{entity}] {message}")


def _record_upsert(stats, entity, created):
    (stats.created if created else stats.updated)[entity] += 1


def _league_abbrev(code):
    """League.abbrev must match ``^[A-Z0-9]+$`` and fit 10 chars
    (core/models/league.py League.abbrev) -- derive it from the CMS league id
    itself (e.g. "LineNL" -> "LINENL") rather than inventing a new code."""
    return re.sub(r"[^A-Z0-9]", "", code.upper())[:10] or "LEAGUE"


def _normalize_country(raw):
    """CMS ``Team.country`` (teamSchema, competition.js:331) is a free-text
    default-"" string with no validation. Teams have no country field any more (Q-COUNTRY): a
    real ISO alpha-2 code (or a name that resolves to one) only picks the team's region on
    creation; anything else becomes "" and gives no region."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    code = raw.upper()
    if len(code) == 2 and code in countries:
        return code
    for iso_code, name in countries:
        if str(name).lower() == raw.lower():
            return iso_code
    return ""


def _jsonable(value):
    """Recursively stringify BSON-only types (ObjectId, ...) so a Mongo
    (sub)document can be safely assigned to a Django JSONField."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def _map_run_status(doc):
    """Best-effort mapping from the CMS's opaque numeric ``status`` +
    ``sign`` fields (lineRun.js/mazeRun.js) onto ``RescueRun.Status``.

    The CMS never names its status codes. The only hard evidence is every
    judge timer screen (``public/javascripts/judge/{line,maze}_20{25,26}*.js``)
    calling ``upload_run({status: 2})`` the instant the clock stops -- so
    "2" means "scored, timer done". ``sign.captain``/``sign.referee`` are
    only populated once both signatures are collected on the digital
    scoresheet, which is scoreboard's SIGNED state. There is no CMS
    analog for a cancelled run (a run that is not played is deleted, not cancelled).
    """
    sign = doc.get("sign") or {}
    if sign.get("captain") and sign.get("referee"):
        return RescueRun.Status.SIGNED
    started = bool(doc.get("started"))
    try:
        raw_status = int(doc.get("status") or 0)
    except TypeError, ValueError:
        raw_status = 0
    if not started and raw_status <= 0:
        return RescueRun.Status.PENDING
    if raw_status >= 2:
        return RescueRun.Status.SCORED
    if raw_status == 1:
        return RescueRun.Status.PENDING
    return RescueRun.Status.RUNNING


def _stamp_tournament_provenance(tournament, competition_id, stats):
    """Record the source Competition on the Tournament and refuse to
    import a *different* competition into an already-linked tournament --
    the migration plan's documented design
    (rcj-rescue-cms-1/.claude/skills/cms-migration/MIGRATION_PLAN.md:347:
    "legacy ObjectId in Tournament.external_ref['cms_competition_id']")."""
    external_ref = dict(tournament.external_ref or {})
    cms_id = str(competition_id)
    existing = external_ref.get("cms_competition_id")
    if existing and existing != cms_id:
        raise CommandError(
            f"Tournament {tournament.slug!r} is already linked to CMS competition "
            f"{existing!r}; refusing to relink it to {cms_id!r}. Use a different "
            "--tournament-slug."
        )
    if existing != cms_id:
        external_ref["cms_competition_id"] = cms_id
        tournament.external_ref = external_ref
        tournament.save(update_fields=["external_ref"])
        stats.updated["tournament"] += 1


def _import_leagues(competition_doc, tournament, stats, *, strict):
    """competition.leagues[] -> core.League (Line/Maze only).

    Natural key: (tournament, name) -- the same pair core.League already
    enforces via ``core_league_tournament_name_uniq``. An existing league
    with that name is reused as-is only if it is already a Rescue league
    whose ``RescueLeagueConfig.subleague`` matches; anything else (a Soccer
    league, a Rescue league of another subleague) is a row error -- the
    import never converts or renames a league a host already owns. New
    leagues go through ``provision_rescue_league``, the same path as
    LeagueCreateView, so they get the same Main competition stage.

    Returns ``(leagues_by_code, created_codes)``.
    """
    leagues_by_code = {}
    created_codes = set()
    next_order = (
        League.objects.filter(tournament=tournament).aggregate(Max("order"))["order__max"] or 0
    ) + 1
    for entry in competition_doc.get("leagues", []):
        code = entry.get("league")
        info = _CMS_LEAGUE_INFO.get(code)
        if info is None:
            _record_skip(
                stats,
                "league",
                f"CMS league {code!r}: this command imports Line/Maze leagues only "
                "-- league, its teams, maps and runs are all skipped.",
            )
            continue
        subleague, display_name = info
        league_obj = (
            League.objects.select_related("rescue_config")
            .filter(tournament=tournament, name=display_name)
            .first()
        )
        if league_obj is not None:
            config = getattr(league_obj, "rescue_config", None)
            if league_obj.league_type != League.Type.RESCUE or config is None:
                _handle_row_error(
                    stats,
                    strict,
                    "league",
                    f"CMS league {code!r}: existing league {display_name!r} is not a provisioned "
                    f"Rescue league (league_type={league_obj.league_type!r}); refusing to convert "
                    "it -- rename it or import into another tournament.",
                )
                continue
            if config.subleague != subleague:
                _handle_row_error(
                    stats,
                    strict,
                    "league",
                    f"CMS league {code!r}: existing league {display_name!r} is subleague "
                    f"{config.subleague!r}, expected {subleague.value!r}; the subleague cannot "
                    "change.",
                )
                continue
            stats.updated["league"] += 1
        else:
            try:
                with transaction.atomic():
                    league_obj = League.objects.create(
                        tournament=tournament,
                        name=display_name,
                        abbrev=_league_abbrev(code),
                        league_type=League.Type.RESCUE,
                        order=next_order,
                    )
                    provision_rescue_league(league_obj, subleague)
            except IntegrityError as exc:
                _handle_row_error(
                    stats, strict, "league", f"CMS league {code!r} ({display_name!r}): {exc}"
                )
                continue
            next_order += 1
            created_codes.add(code)
            stats.created["league"] += 1
            stats.created["stage"] += Stage.objects.filter(league=league_obj).count()
        leagues_by_code[code] = league_obj
    return leagues_by_code, created_codes


def _import_stages(leagues_by_code, created_codes, stats, *, strict):
    """The "Main competition" Stage of each imported (Line/Maze) League.

    Newly created leagues already have it from ``provision_rescue_league``.
    For an existing league it is looked up and, only if missing, created;
    an existing stage of the wrong app/type is a row error and is never
    retyped (it may own another app's config and matches).
    """
    stages_by_code = {}
    for code, league_obj in leagues_by_code.items():
        subleague, _ = _CMS_LEAGUE_INFO[code]
        stage_type = SUBLEAGUE_STAGE_TYPES[subleague]
        stage_obj = Stage.objects.filter(league=league_obj, name=MAIN_STAGE_NAME).first()
        if stage_obj is None:
            next_order = (
                Stage.objects.filter(league=league_obj).aggregate(Max("order"))["order__max"] or 0
            ) + 1
            stage_obj = Stage.objects.create(
                league=league_obj,
                name=MAIN_STAGE_NAME,
                order=next_order,
                league_app=RESCUE_APP_LABEL,
                stage_type=stage_type,
            )
            stats.created["stage"] += 1
        elif stage_obj.league_app != RESCUE_APP_LABEL or stage_obj.stage_type != stage_type:
            _handle_row_error(
                stats,
                strict,
                "stage",
                f"league {league_obj.name!r}: existing stage {MAIN_STAGE_NAME!r} is "
                f"{stage_obj.league_app}/{stage_obj.stage_type}, expected "
                f"{RESCUE_APP_LABEL}/{stage_type}; refusing to retype it.",
            )
            continue
        elif code not in created_codes:
            stats.updated["stage"] += 1
        stages_by_code[code] = stage_obj
    return stages_by_code


def _import_ranking_configs(competition_doc, stages_by_code, stats):
    """competition.leagues[].{num,mode} -> RescueRankingConfig (the CMS ``disclose`` key is
    ignored: nothing is public until the committee publishes), one row per Stage (OneToOne,
    so update_or_create is always safe)."""
    for entry in competition_doc.get("leagues", []):
        code = entry.get("league")
        stage_obj = stages_by_code.get(code)
        if stage_obj is None:
            continue  # league itself already skipped+reported by _import_leagues
        mode = entry.get("mode") or "SUM_OF_BEST_N_GAMES"
        count_mode = _CMS_COUNT_MODES.get(mode)
        if count_mode is None:
            _record_skip(
                stats,
                "ranking_config",
                f"{code}: CMS ranking mode {mode!r} is not imported. "
                "The stage is left at the default run counting.",
            )
            continue
        try:
            best_n = max(int(entry.get("num", 20)), 1)
        except TypeError, ValueError:
            best_n = 20
        _config, created = RescueRankingConfig.objects.update_or_create(
            stage=stage_obj,
            defaults={"count_mode": count_mode, "best_n": best_n},
        )
        _record_upsert(stats, "ranking_config", created)


def _import_named(
    collection, model, entity, competition_id, tournament, stats, *, strict, group=None
):
    """CMS ``Field`` (competition.js fieldSchema) -> rescue-group core.Field.
    Tournament-scoped, no league -- matches the source exactly. With ``group`` the row is
    looked up in that group only; a name already used by a location of another group stops
    the import."""
    objs_by_id = {}
    for doc in collection.find({"competition": competition_id}):
        name = (doc.get("name") or "").strip()
        if not name:
            _handle_row_error(stats, strict, entity, f"{entity} {doc['_id']}: blank/missing name.")
            continue
        lookup, defaults = {"tournament": tournament, "name": name}, {}
        if group is not None:
            clash = model.objects.filter(**lookup).exclude(group=group).first()
            if clash is not None:
                raise CommandError(
                    f"[{entity}] CMS field {name!r} has the name of a location in "
                    f"{clash.get_group_display()}; rename that location on "
                    f"{clash.rename_page} and import again."
                )
            lookup["group"] = group
            defaults["short_name"] = model.free_short_name(tournament.pk, name)
        obj, created = model.objects.get_or_create(**lookup, defaults=defaults)
        _record_upsert(stats, entity, created)
        objs_by_id[doc["_id"]] = obj
    return objs_by_id


def _round_names(collection, competition_id, stats, *, strict):
    """CMS ``Round`` (roundSchema) is per competition; here a round belongs to a stage, so only
    the names are read now and ``_import_runs`` creates the round in each run's stage."""
    names = {}
    for doc in collection.find({"competition": competition_id}):
        name = (doc.get("name") or "").strip()
        if not name:
            _handle_row_error(stats, strict, "round", f"round {doc['_id']}: blank/missing name.")
            continue
        names[doc["_id"]] = name
    return names


def _import_teams(db, competition_id, tournament, leagues_by_code, stats, *, strict):
    """CMS ``Team`` (competition.js teamSchema) -> core.Team.

    Deviates from the illustrative ``_import_teams(competition_doc,
    tournament)`` signature in the assignment: teams need the Mongo
    handle (to query the ``teams`` collection directly, filtered by
    ``competition``), the resolved league map, and stats/strict plumbing.
    The return contract -- ``dict[ObjectId, Team]`` -- is unchanged.

    Idempotency key: ``external_ref["cms_team_id"]`` (core.Team already
    carries a JSON ``external_ref`` bag for exactly this purpose --
    core/models/team.py, "a JSON bag for future ecosystem-sync IDs").
    """
    teams_by_id = {}
    for doc in db.teams.find({"competition": competition_id}):
        code = doc.get("league")
        league_obj = leagues_by_code.get(code)
        if league_obj is None:
            _record_skip(
                stats,
                "team",
                f"team {doc.get('name', doc['_id'])!r}: league {code!r} was not imported "
                "(unsupported, or refused -- see above), team skipped.",
            )
            continue

        cms_id = str(doc["_id"])
        name = doc.get("name") or f"Team {cms_id[-6:]}"
        country = _normalize_country(doc.get("country", ""))
        external_ref = {"cms_team_id": cms_id, "cms_competition_id": str(competition_id)}
        if doc.get("teamCode"):
            external_ref["cms_team_code"] = doc["teamCode"]

        try:
            team_obj = Team.objects.get(league=league_obj, external_ref__cms_team_id=cms_id)
        except Team.DoesNotExist:
            team_obj = None
        except Team.MultipleObjectsReturned:
            _handle_row_error(
                stats,
                strict,
                "team",
                f"team {name!r}: multiple existing rows already share cms_team_id={cms_id!r}.",
            )
            continue

        if team_obj is not None:
            changed_fields = []
            for attr, value in (("name", name),):
                if getattr(team_obj, attr) != value:
                    setattr(team_obj, attr, value)
                    changed_fields.append(attr)
            # Merge, never replace: other sync keys on the team survive.
            # A teamCode removed in the CMS is dropped rather than left stale.
            merged_ref = {**(team_obj.external_ref or {}), **external_ref}
            if "cms_team_code" not in external_ref:
                merged_ref.pop("cms_team_code", None)
            if team_obj.external_ref != merged_ref:
                team_obj.external_ref = merged_ref
                changed_fields.append("external_ref")
            if changed_fields:
                try:
                    with transaction.atomic():
                        team_obj.save(update_fields=changed_fields)
                except IntegrityError as exc:
                    _handle_row_error(
                        stats, strict, "team", f"team {name!r} in league {code!r}: {exc}"
                    )
                    # The team row itself exists and stays linkable for runs;
                    # only this update is skipped.
                    team_obj.refresh_from_db()
                    teams_by_id[doc["_id"]] = team_obj
                    continue
            stats.updated["team"] += 1
        else:
            try:
                with transaction.atomic():
                    team_obj = Team.objects.create(
                        league=league_obj,
                        name=name,
                        regions=[region] if (region := region_for_country(country)) else [],
                        external_ref=external_ref,
                    )
            except IntegrityError as exc:
                _handle_row_error(stats, strict, "team", f"team {name!r} in league {code!r}: {exc}")
                continue
            stats.created["team"] += 1

        teams_by_id[doc["_id"]] = team_obj
    return teams_by_id


def _map_defaults(doc):
    """RescueMap fields shared by Line and Maze CMS map documents."""
    return {
        "width": max(int(doc.get("width") or 1), 1),
        "length": max(int(doc.get("length") or 1), 1),
        "height": max(int(doc.get("height") or 1), 1),
        "duration_seconds": max(int(doc.get("duration") or 480), 1),
        "is_finished": bool(doc.get("finished")),
    }


def _import_line_maps(db, competition_id, stages_by_code, stats, *, strict):
    """CMS ``LineMap`` (models/lineMap.js) -> RescueMap.

    Each tile references its ``TileType`` (models/lineMap.js
    ``tileTypeSchema``) by ObjectId. The whole ``tiletypes`` collection is
    loaded once and every reference is replaced by the type document
    (image, gaps, intersections, seesaw, paths) before
    ``normalize_line_map_definition`` runs, so judging keeps the tile's
    gap/intersection/seesaw points. A reference with no matching
    ``TileType`` is reported as a row error (the map is still imported,
    with that tile normalized to a straight tile); ``--strict`` aborts.
    """
    tile_types = {str(t["_id"]): _jsonable(t) for t in db.tiletypes.find()}
    maps_by_id = {}
    for raw_doc in db.linemaps.find({"competition": competition_id}):
        doc = _jsonable(raw_doc)
        code = doc.get("league")
        stage_obj = stages_by_code.get(code)
        if stage_obj is None:
            _handle_row_error(
                stats,
                strict,
                "line_map",
                f"map {doc.get('name', doc['_id'])!r}: league {code!r} has no imported Stage.",
            )
            continue
        name = doc.get("name") or f"Map {doc['_id'][-6:]}"
        tiles = {}
        unresolved = set()
        for t in doc.get("tiles") or []:
            if not isinstance(t, dict):
                continue
            type_ref = t.get("tileType")
            if isinstance(type_ref, str) and type_ref in tile_types:
                t = {**t, "tileType": tile_types[type_ref]}
            elif not isinstance(type_ref, dict):
                unresolved.add(str(type_ref))
            tiles[f"{t.get('x')},{t.get('y')},{t.get('z')}"] = t
        if unresolved:
            _handle_row_error(
                stats,
                strict,
                "line_map",
                f"map {name!r}: unresolved TileType reference(s) "
                f"{', '.join(sorted(unresolved))}; those tiles were imported as straight tiles.",
            )
        definition = normalize_line_map_definition({**doc, "tiles": tiles})
        victims = doc.get("victims") or {}
        defaults = {
            **_map_defaults(doc),
            "live_victims": max(int(victims.get("live", 2) or 0), 0),
            "dead_victims": max(int(victims.get("dead", 1) or 0), 0),
            "definition": definition,
        }
        map_obj, created = RescueMap.objects.update_or_create(
            stage=stage_obj, name=name, defaults=defaults
        )
        _record_upsert(stats, "line_map", created)
        maps_by_id[raw_doc["_id"]] = map_obj
    return maps_by_id


def _import_maze_maps(db, competition_id, stages_by_code, stats, *, strict):
    """CMS ``MazeMap`` (models/mazeMap.js) -> RescueMap.

    Unlike Line, Maze cells embed their own ``tile`` subdocument (victims,
    walls, ramps, ...) directly -- no external collection needed, so
    ``normalize_maze_map_definition`` (which already accepts a raw
    ``cells`` list, not just the dict shape the editor UI produces)
    reproduces the source faithfully.
    """
    maps_by_id = {}
    for raw_doc in db.mazemaps.find({"competition": competition_id}):
        doc = _jsonable(raw_doc)
        code = doc.get("league")
        stage_obj = stages_by_code.get(code)
        if stage_obj is None:
            _handle_row_error(
                stats,
                strict,
                "maze_map",
                f"map {doc.get('name', doc['_id'])!r}: league {code!r} has no imported Stage.",
            )
            continue
        name = doc.get("name") or f"Map {doc['_id'][-6:]}"
        definition = normalize_maze_map_definition(doc)
        defaults = {**_map_defaults(doc), "definition": definition}
        map_obj, created = RescueMap.objects.update_or_create(
            stage=stage_obj, name=name, defaults=defaults
        )
        _record_upsert(stats, "maze_map", created)
        maps_by_id[raw_doc["_id"]] = map_obj
    return maps_by_id


def _import_runs(
    collection,
    competition_id,
    round_names,
    fields_by_id,
    maps_by_id,
    teams_by_id,
    stats,
    *,
    entity,
    strict,
):
    """Shared body for CMS ``LineRun``/``MazeRun`` -> RescueRun.

    Identity: the CMS run ``_id``, stored as
    ``RescueRun.external_ref["cms_run_id"]`` and looked up within the
    map's stage. Nothing else identifies a CMS run: round/field/map are
    shared by every team scheduled on that map in that round, and runs
    without a team (empty schedule slots) have no natural key at all.
    A re-import updates the same run in place.
    """
    for doc in collection.find({"competition": competition_id}):
        run_ref = str(doc["_id"])
        round_name = round_names.get(doc.get("round"))
        field_obj = fields_by_id.get(doc.get("field"))
        map_obj = maps_by_id.get(doc.get("map"))
        team_ref = doc.get("team")
        team_obj = teams_by_id.get(team_ref) if team_ref else None

        missing = []
        if round_name is None:
            missing.append(f"round={doc.get('round')}")
        if field_obj is None:
            missing.append(f"field={doc.get('field')}")
        if map_obj is None:
            missing.append(f"map={doc.get('map')}")
        if team_ref and team_obj is None:
            missing.append(f"team={team_ref}")
        if missing:
            _handle_row_error(
                stats,
                strict,
                entity,
                f"run {run_ref}: unresolved reference(s) -- {', '.join(missing)}.",
            )
            continue

        round_obj, round_created = RescueRound.objects.get_or_create(
            stage=map_obj.stage, name=round_name
        )
        if round_created:
            _record_upsert(stats, "round", True)

        time_doc = doc.get("time") or {}
        time_seconds = max(int(time_doc.get("minutes", 0) or 0), 0) * 60 + max(
            int(time_doc.get("seconds", 0) or 0), 0
        )
        adjustment = max(min(int(doc.get("adjustment") or 0), 100), -100)

        defaults = {
            "team": team_obj,
            "normalization_group": doc.get("normalizationGroup") or "",
            "score": int(doc.get("score") or 0),
            # mazeRun has no raw_score field at all (mazeRun.js schema);
            # fall back to score so an unadjusted maze run round-trips.
            "raw_score": int(doc.get("raw_score", doc.get("score", 0)) or 0),
            "time_seconds": time_seconds,
            "status": RescueRun.status_for_result(
                _map_run_status(doc), int(doc.get("score") or 0), time_seconds
            ),
            "adjustment": adjustment,
            "comment": doc.get("comment") or "",
            # start_time is intentionally NOT set from CMS: CMS's
            # ``startTime`` (lineRun.js/mazeRun.js) is a schedule-relative
            # offset Number, not a wall-clock epoch -- converting it needs
            # the tournament's schedule anchor, out of scope here. Any
            # value a scoreboard user has already set is left untouched.
        }

        try:
            run_obj = RescueRun.objects.get(stage=map_obj.stage, external_ref__cms_run_id=run_ref)
            created = False
        except RescueRun.DoesNotExist:
            run_obj = RescueRun(stage=map_obj.stage)
            created = True
        except RescueRun.MultipleObjectsReturned:
            _handle_row_error(
                stats,
                strict,
                entity,
                f"run {run_ref}: multiple existing rows already share cms_run_id={run_ref!r}.",
            )
            continue
        run_obj.round = round_obj
        run_obj.field = field_obj
        run_obj.map = map_obj
        for key, value in defaults.items():
            setattr(run_obj, key, value)
        run_obj.external_ref = {
            **(run_obj.external_ref or {}),
            "cms_run_id": run_ref,
            "cms_competition_id": str(competition_id),
        }

        try:
            run_obj.full_clean()
        except ValidationError as exc:
            _handle_row_error(stats, strict, entity, f"run {run_ref}: {exc.message_dict}")
            continue

        try:
            with transaction.atomic():
                run_obj.save()
        except IntegrityError as exc:
            _handle_row_error(stats, strict, entity, f"run {run_ref}: {exc}")
            continue
        _record_upsert(stats, entity, created)


class Command(BaseCommand):
    help = (
        "Import a CMS Rescue competition (Line + Maze only) into an existing scoreboard Tournament."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--mongo-uri", required=True, help="Mongo connection URI, including the database name."
        )
        parser.add_argument(
            "--competition-id", required=True, help="Source Competition's Mongo ObjectId (hex)."
        )
        parser.add_argument(
            "--tournament-slug",
            required=True,
            help="Existing scoreboard Tournament to import into.",
        )
        parser.add_argument(
            "--dry-run", action="store_true", help="Roll back at the end; print what WOULD happen."
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Abort the whole import on the first row-level mapping failure instead of "
            "skipping the row and reporting it in the summary.",
        )

    def handle(self, *args, **options):
        strict = options["strict"]
        dry_run = options["dry_run"]

        try:
            competition_id = ObjectId(options["competition_id"])
        except (InvalidId, TypeError) as exc:
            raise CommandError(
                f"--competition-id {options['competition_id']!r} is not a valid ObjectId."
            ) from exc

        try:
            tournament = Tournament.objects.get(slug=options["tournament_slug"])
        except Tournament.DoesNotExist as exc:
            raise CommandError(
                f"No Tournament with slug {options['tournament_slug']!r}. Create it in scoreboard first "
                "-- import_cms never creates a Tournament (the CMS Competition has no region/dates/timezone)."
            ) from exc

        client = get_mongo_client(options["mongo_uri"])
        try:
            db = client.get_default_database()
        except ConfigurationError as exc:
            raise CommandError(
                "--mongo-uri must include a database name, e.g. mongodb://host/rcj_rescue."
            ) from exc

        try:
            competition_doc = db.competitions.find_one({"_id": competition_id})
        except PyMongoError as exc:
            raise CommandError(f"Could not read from Mongo: {exc}") from exc
        if competition_doc is None:
            raise CommandError(
                f"No Competition found with _id={competition_id} in database {db.name!r}."
            )

        stats = ImportStats()

        with import_context("rescue_cms"), transaction.atomic():
            # Under the row lock, like the CatiGoal committer: an archive that commits
            # while Mongo is read still stops the import.
            try:
                tournament = lock_tournament(tournament.pk)
            except TournamentArchived as exc:
                raise CommandError(
                    f"Tournament {tournament.slug!r} is archived and read-only; unarchive it first."
                ) from exc
            sid = transaction.savepoint()

            _stamp_tournament_provenance(tournament, competition_id, stats)

            leagues_by_code, created_codes = _import_leagues(
                competition_doc, tournament, stats, strict=strict
            )
            stages_by_code = _import_stages(leagues_by_code, created_codes, stats, strict=strict)
            _import_ranking_configs(competition_doc, stages_by_code, stats)

            round_names = _round_names(db.rounds, competition_id, stats, strict=strict)
            fields_by_id = _import_named(
                db.fields,
                Field,
                "field",
                competition_id,
                tournament,
                stats,
                strict=strict,
                group=Field.Group.RESCUE,
            )
            teams_by_id = _import_teams(
                db, competition_id, tournament, leagues_by_code, stats, strict=strict
            )

            maps_by_id = {
                **_import_line_maps(db, competition_id, stages_by_code, stats, strict=strict),
                **_import_maze_maps(db, competition_id, stages_by_code, stats, strict=strict),
            }

            _import_runs(
                db.lineruns,
                competition_id,
                round_names,
                fields_by_id,
                maps_by_id,
                teams_by_id,
                stats,
                entity="line_run",
                strict=strict,
            )
            _import_runs(
                db.mazeruns,
                competition_id,
                round_names,
                fields_by_id,
                maps_by_id,
                teams_by_id,
                stats,
                entity="maze_run",
                strict=strict,
            )

            if dry_run:
                transaction.savepoint_rollback(sid)
            else:
                transaction.savepoint_commit(sid)

        self._print_summary(stats, dry_run=dry_run)

    def _print_summary(self, stats, *, dry_run):
        heading = "Import summary" + (
            " (DRY RUN -- rolled back, nothing was written)" if dry_run else ""
        )
        self.stdout.write(self.style.MIGRATE_HEADING(heading))

        entities = sorted(set(stats.created) | set(stats.updated) | set(stats.skipped))
        for entity in entities:
            self.stdout.write(
                f"  {entity}: created={stats.created[entity]} updated={stats.updated[entity]} "
                f"skipped={stats.skipped[entity]}"
            )

        if stats.skip_notes:
            self.stdout.write(
                self.style.WARNING("Skipped rows (no scoreboard-side model / unsupported yet):")
            )
            for note in stats.skip_notes:
                self.stdout.write(f"  {note}")

        self.stdout.write(self.style.WARNING("Collections never queried by this command:"))
        for name, reason in _SKIPPED_COLLECTIONS.items():
            self.stdout.write(f"  {name}: {reason}")

        if stats.failures:
            self.stdout.write(
                self.style.ERROR(f"Failed rows ({len(stats.failures)}), NOT imported:")
            )
            for failure in stats.failures:
                self.stdout.write(f"  {failure}")
        else:
            self.stdout.write(self.style.SUCCESS("No failed rows."))
