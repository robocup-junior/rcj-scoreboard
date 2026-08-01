"""Apply a Plan to the database in one transaction.

Parents (Tournament/League/Stage/StageRound/Team/Venue/StageEntry/Referee)
go through get_or_create (idempotent) — tens of rows. Matches use the fast
path: bulk_create for new rows (codes + points computed in Python; the DB
CheckConstraints remain the backstop), and per-row save() only for the small
changed-delta slice (preserving audit + the optimistic-lock version path).
"""

import datetime
import zoneinfo
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone as djtz

from core.models import (
    League,
    Region,
    Stage,
    StageEntry,
    StageRound,
    Team,
    Tournament,
    TournamentMembership,
    Venue,
)
from soccer.models import Match, MatchReferee, Referee, SoccerStageConfig

from .plan import Action
from .stages import ROUND_ROBIN, SINGLE_ELIM, SWISS


def _ensure_soccer_config(stage, ps):
    """Persist the per-type SoccerStageConfig for an imported stage so it is a
    first-class soccer stage (standings num_qualifiers, Swiss next-round
    generation, single-elim capacity all read this OneToOne). Without it the
    planner's swiss_rounds/rr_legs/se_bracket_size would be computed and
    discarded, and those features silently degrade for imported tournaments."""
    if ps.stage_type == SWISS:
        field, value = "swiss_rounds", ps.swiss_rounds
    elif ps.stage_type == ROUND_ROBIN:
        field, value = "rr_legs", ps.rr_legs or 1
    elif ps.stage_type == SINGLE_ELIM:
        field, value = "se_bracket_size", ps.se_bracket_size or 2
    else:
        return
    config, created = SoccerStageConfig.objects.get_or_create(stage=stage, defaults={field: value})
    # On re-import, sync the value if the feed changed it (e.g. more Swiss
    # rounds published) — otherwise swiss_rounds/rr_legs/se_bracket_size would
    # go stale while the StageRound rows below already reflect the new feed.
    if not created and getattr(config, field) != value:
        setattr(config, field, value)
        config.save(update_fields=[field])


def _find_renamed_stage(lg, ps, planned_seqs, planned_names):
    """Return the local stage that a feed RENAME turned into ``ps``, or None.

    Matches are identified tournament-wide by their CatiGoal number, so a
    renamed stage's fixtures still live under the old-name local stage. Adopt
    that stage only when the evidence is unambiguous: every planned feed
    number that exists locally lives in ONE league stage, that stage's name is
    no longer in the feed (otherwise the matches merely moved between two
    live stages), and the stage type is unchanged (a reclassified stage has
    different fixture semantics and must not be silently merged). Extraction
    is done in Python, mirroring snapshot.py, to stay backend-agnostic."""
    if not planned_seqs:
        return None
    owner_pks = set()
    for stage_id, ext in Match.objects.filter(stage__league=lg).values_list(
        "stage_id", "external_ref"
    ):
        if ((ext or {}).get("catigoal") or {}).get("number") in planned_seqs:
            owner_pks.add(stage_id)
    if len(owner_pks) != 1:
        return None
    stage = Stage.objects.get(pk=owner_pks.pop())
    if stage.name in planned_names or stage.stage_type != ps.stage_type:
        return None
    return stage


class ImportConflict(Exception):
    """A local tournament already owns the planned slug but is NOT this
    CatiGoal import (different region / hand-built / different source). Raised
    instead of silently merging the imported graph into a foreign tournament."""


@dataclass
class ImportResult:
    created: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)
    tournament_slug: str = (
        ""  # persisted local slug (may differ from the CatiGoal code after a rename)
    )


def _parse_dt(value, tzname):
    if not value:
        return None
    naive = datetime.datetime.fromisoformat(value)
    return naive.replace(tzinfo=zoneinfo.ZoneInfo(tzname))


def _parse_duration(value):
    if not value:
        return None
    h, m, s = (int(x) for x in value.split(":"))
    return datetime.timedelta(hours=h, minutes=m, seconds=s)


def _sync_match_referees(plan, stage_by_key, referee_by_name):
    """Reconcile each match's officials to the feed.

    CatiGoal is authoritative for referee assignments, and the assignments it
    publishes are already valid there — but ``MatchReferee.clean()`` re-checks
    LOCAL ``RefereeAvailability`` / ``RefereeLeagueEligibility`` rows the import
    never creates, so it would reject every assignment. We therefore write links
    with ``bulk_create`` / ``bulk_update``, deliberately bypassing that
    validation (the same trust-CatiGoal posture as the rest of the importer).

    Every feed match is reconciled (create/update/skip alike) so the assignment
    set always mirrors the feed and tournaments imported before this existed
    backfill on the next refresh. The reconciliation is a diff, so an unchanged
    feed writes nothing. The first referee on a match is the main official; the
    rest are assistants. Byes never get officials (mirrors the model invariant),
    and a name the feed lists but the roster lacks is skipped defensively.
    """
    from collections import defaultdict

    stage_pks = {stage.pk for stage in stage_by_key.values()}
    match_by_key = {
        (m.stage_id, m.sequence): m for m in Match.objects.filter(stage_id__in=stage_pks)
    }

    desired = {}  # match_pk -> {referee_pk: role}
    for pm in plan.matches:
        stage = stage_by_key[pm.stage_key]
        match = match_by_key.get((stage.pk, pm.sequence))
        if match is None or match.is_bye:
            continue
        want = {}
        for i, name in enumerate(pm.referees):
            ref = referee_by_name.get(tuple(name))
            if ref is None:
                continue
            want[ref.pk] = MatchReferee.Role.MAIN if i == 0 else MatchReferee.Role.ASSISTANT
        desired[match.pk] = want

    existing = defaultdict(dict)  # match_pk -> {referee_pk: MatchReferee}
    for mr in MatchReferee.objects.filter(match_id__in=desired.keys()):
        existing[mr.match_id][mr.referee_id] = mr

    to_create, to_update, to_delete = [], [], []
    for match_pk, want in desired.items():
        current = existing.get(match_pk, {})
        for ref_pk, mr in current.items():
            if ref_pk not in want:
                to_delete.append(mr.pk)
        for ref_pk, role in want.items():
            mr = current.get(ref_pk)
            if mr is None:
                to_create.append(MatchReferee(match_id=match_pk, referee_id=ref_pk, role=role))
            elif mr.role != role:
                mr.role = role
                to_update.append(mr)

    if to_delete:
        MatchReferee.objects.filter(pk__in=to_delete).delete()
    if to_create:
        MatchReferee.objects.bulk_create(to_create, batch_size=500)
    if to_update:
        MatchReferee.objects.bulk_update(to_update, ["role"], batch_size=500)


@transaction.atomic
def commit_plan(plan, params, *, actor):
    result = ImportResult(created={}, updated={}, skipped={})
    pt = plan.tournament
    cat_slug = params.slug or pt.slug.upper()

    # ---- tournament ----
    # Resolve by CatiGoal identity first (survives a local slug rename), then
    # refuse a bare slug collision with a tournament that is NOT this import —
    # never merge the imported graph into a foreign/other-region tournament.
    region = Region.objects.get(slug=params.region_slug)
    tournament = Tournament.objects.filter(external_ref__catigoal__slug=cat_slug).first()
    if tournament is None:
        clash = Tournament.objects.filter(slug=pt.slug).first()
        if clash is not None:
            raise ImportConflict(
                f"A tournament with slug {pt.slug!r} already exists and is not a "
                f"CatiGoal import of {cat_slug!r}; refusing to merge into it."
            )
        tournament = Tournament.objects.create(
            slug=pt.slug,
            name=pt.name,
            region=region,
            timezone=pt.timezone,
            start_date=plan.tournament_start_date,
            end_date=plan.tournament_end_date,
            is_public=params.is_public,
            points_win=params.points_win,
            points_draw=params.points_draw,
            points_loss=params.points_loss,
            external_ref={
                "catigoal": {
                    "slug": cat_slug,
                    "source_url": pt.source_url,
                    "header_type": pt.header_type,
                    # Persist the host's import choices so a one-click refresh
                    # (TournamentCatigoalRefreshView) can reproduce them. The
                    # rest of the params live on the Tournament (region, tz,
                    # points, is_public).
                    "default_country": params.default_country,
                    "import_scores": params.import_scores,
                }
            },
        )
        # Mirror TournamentCreateView: a non-superuser creator (here the
        # importing region admin) gets a durable host membership, so they keep
        # tournament-scoped access even if their region role is later removed.
        # Superusers are skipped (is_superuser already grants every right).
        if actor is not None and not actor.is_superuser:
            TournamentMembership.objects.get_or_create(
                user=actor,
                tournament=tournament,
                defaults={"role": TournamentMembership.Role.HOST},
            )
    elif tournament.region_id != region.id:
        # The slug exists as a CatiGoal import, but in a DIFFERENT region than
        # the one the caller is authorized for. Resolving by identity alone
        # would let a region-A admin re-import/update region-B's tournament
        # (the web confirm only checks the caller against the posted region).
        # Refuse — the import must run from the owning region.
        raise ImportConflict(
            f"CatiGoal tournament {cat_slug!r} already exists in a different "
            f"region; re-import it from that region."
        )
    tournament = Tournament.objects.select_for_update().get(pk=tournament.pk)

    # On re-import, honour a corrected timezone (operator override or a feed
    # that now publishes one): the existing tournament's tz is what fixtures
    # below are parsed with, so sync it before applying any scheduled_start.
    if tournament.timezone != pt.timezone:
        tournament.timezone = pt.timezone
        tournament.save(update_fields=["timezone"])

    # Keep the persisted import settings current so a later one-click refresh
    # reproduces the most recent full-import choices (and backfills tournaments
    # imported before these keys existed). No-op when nothing changed.
    cat = dict((tournament.external_ref or {}).get("catigoal", {}))
    desired = {
        **cat,
        "slug": cat_slug,
        "source_url": pt.source_url,
        "header_type": pt.header_type,
        "default_country": params.default_country,
        "import_scores": params.import_scores,
    }
    if cat != desired:
        tournament.external_ref = {**(tournament.external_ref or {}), "catigoal": desired}
        tournament.save(update_fields=["external_ref"])

    # ---- leagues ----
    # League.save() uppercases abbrev; get_or_create must query with the same
    # case to avoid a unique-constraint collision on re-import.
    league_by_abbrev = {}
    for pl in plan.leagues:
        abbrev_upper = pl.abbrev.upper()
        lg, created = League.objects.get_or_create(
            tournament=tournament,
            abbrev=abbrev_upper,
            defaults=dict(
                name=pl.name,
                order=pl.order,
                league_type=League.Type.SOCCER,
                points_win=params.points_win,
                points_draw=params.points_draw,
                points_loss=params.points_loss,
            ),
        )
        if not created and (
            lg.league_type != League.Type.SOCCER
            or lg.points_win is None
            or lg.points_draw is None
            or lg.points_loss is None
        ):
            lg.league_type = League.Type.SOCCER
            lg.points_win = params.points_win
            lg.points_draw = params.points_draw
            lg.points_loss = params.points_loss
            lg.save(update_fields=["league_type", "points_win", "points_draw", "points_loss"])
        league_by_abbrev[pl.abbrev] = lg

    # ---- stages + (swiss-only) stage rounds ----
    # A stage's identity here is (league, name); the planner's ps.order is only
    # advisory. The DB is unique on (league, order), and a refresh can plan a
    # NEW-named stage onto an order an existing stage already holds (the feed
    # published a stage mid-sequence, renamed one, or the host hand-built a
    # local stage in the slot). Existing stages must never be renumbered —
    # match codes embed stage.order at creation and fixture placeholders
    # reference those codes — so a name miss first checks for a feed RENAME of
    # an already-imported stage (the planned stage's feed match numbers all
    # live in one local stage whose name left the feed: adopt it in place,
    # keeping its order/matches/codes), and only then creates a new stage,
    # appended on the league's next free order if the planned one is taken.
    planned_seqs_by_key = {}  # (league_abbrev, stage name) -> {feed match numbers}
    for pm in plan.matches:
        planned_seqs_by_key.setdefault(pm.stage_key, set()).add(pm.sequence)
    planned_names_by_league = {}  # league_abbrev -> {planned stage names}
    for ps in plan.stages:
        planned_names_by_league.setdefault(ps.league_abbrev, set()).add(ps.name)

    orders_by_league = {}  # league pk -> set of taken orders
    stage_by_key = {}
    round_by_stage_idx = {}
    for ps in plan.stages:
        lg = league_by_abbrev[ps.league_abbrev]
        taken = orders_by_league.setdefault(
            lg.pk, set(Stage.objects.filter(league=lg).values_list("order", flat=True))
        )
        stage = Stage.objects.filter(league=lg, name=ps.name).first()
        if stage is None:
            stage = _find_renamed_stage(
                lg,
                ps,
                planned_seqs_by_key.get(ps.key, set()),
                planned_names_by_league[ps.league_abbrev],
            )
            if stage is not None:
                stage.name = ps.name
                stage.save(update_fields=["name"])
        if stage is None:
            order = ps.order if ps.order not in taken else max(taken) + 1
            stage = Stage.objects.create(
                league=lg, name=ps.name, order=order, league_app="soccer", stage_type=ps.stage_type
            )
        taken.add(stage.order)
        stage_by_key[ps.key] = stage
        _ensure_soccer_config(stage, ps)
        if ps.stage_type == SWISS:
            for idx in ps.stage_round_indexes:
                sr, _ = StageRound.objects.get_or_create(stage=stage, index=idx)
                round_by_stage_idx[(stage.pk, idx)] = sr

    # ---- teams ----
    team_by_cid = {}
    for pt_ in plan.teams:
        lg = league_by_abbrev[pt_.league_abbrev]
        team, _ = Team.objects.get_or_create(
            league=lg,
            external_ref__catigoal__id=pt_.catigoal_id,
            defaults=dict(
                name=pt_.name,
                country=pt_.country,
                external_ref={
                    "catigoal": {"id": pt_.catigoal_id, "affiliation_raw": pt_.affiliation_raw}
                },
            ),
        )
        team_by_cid[pt_.catigoal_id] = team

    # ---- venues ----
    venue_by_name = {}
    for pv in plan.venues:
        v, _ = Venue.objects.get_or_create(
            tournament=tournament, name=pv.name, defaults=dict(short_name=pv.short_name)
        )
        venue_by_name[pv.name] = v

    # ---- stage entries ----
    for pe in plan.stage_entries:
        stage = stage_by_key[pe.stage_key]
        team = team_by_cid[pe.catigoal_team_id]
        StageEntry.objects.get_or_create(stage=stage, team=team, defaults={"group": pe.group})

    # ---- referees ----
    referee_by_name = {}
    for pr in plan.referees:
        ref, _ = Referee.objects.get_or_create(
            tournament=tournament, first_name=pr.first_name, last_name=pr.last_name
        )
        referee_by_name[(pr.first_name, pr.last_name)] = ref

    # ---- matches (fast path) ----
    new_objs = []
    n_create = n_skip = n_update = 0
    now = djtz.now()
    for pm in plan.matches:
        stage = stage_by_key[pm.stage_key]
        if pm.action == Action.SKIP:
            n_skip += 1
            continue
        home = team_by_cid.get(pm.home_team_cid) if pm.home_team_cid else None
        away = team_by_cid.get(pm.away_team_cid) if pm.away_team_cid else None
        sr = (
            round_by_stage_idx.get((stage.pk, pm.stage_round_index))
            if pm.stage_round_index
            else None
        )
        code = f"{stage.league.abbrev}#{stage.order}:{pm.sequence:02d}"
        if pm.is_bye:
            code += ":BYE"
        ext = {
            "catigoal": {
                "slug": cat_slug,
                "number": pm.sequence,
                "last_published": pm.last_published,
            }
        }
        if pm.action == Action.UPDATE:
            # Lock the row: live scoring writes via the match CAS path, not the
            # tournament lock, so without this a result completed between
            # planning and here could be clobbered by the scheduled-field sync.
            obj = (
                Match.objects.select_for_update().filter(stage=stage, sequence=pm.sequence).first()
            )
            if obj is None:
                # The feed moved this already-imported number into a stage the
                # rename adoption above could not resolve (an ambiguous
                # restructure). Never duplicate a feed number into a second
                # stage — leave the local row where it is.
                n_skip += 1
                continue
            obj.external_ref = ext
            # Sync the changed fixture fields from the re-published feed row,
            # but ONLY while the match is still an unplayed scheduled fixture:
            # this app owns the result once it has been played here, so a local
            # result is never overwritten by a re-import. Bye-ness changes
            # (rare) fall through to an external_ref-only touch.
            if obj.status == Match.Status.SCHEDULED and not obj.is_bye and not pm.is_bye:
                obj.home_team = home
                obj.away_team = away
                obj.scheduled_start = _parse_dt(pm.scheduled_start, tournament.timezone)
                obj.duration = _parse_duration(pm.duration)
                obj.venue = venue_by_name.get(pm.venue_name)
                obj.group = pm.group
                obj.stage_round = sr
                # Apply the upstream result only onto a still-unplayed fixture.
                # A result played here is no longer SCHEDULED (outer guard), so
                # this app's result is never overwritten by a re-import.
                if params.import_scores and pm.status == Match.Status.COMPLETED:
                    obj.status = Match.Status.COMPLETED
                    obj.home_goals = pm.home_goals
                    obj.away_goals = pm.away_goals
                    obj.home_points = pm.home_points
                    obj.away_points = pm.away_points
                    obj.reported_by = actor
                    obj.reported_at = now
            obj.save()
            n_update += 1
            continue
        # A completed row (a bye, or — with --import-scores — a both-team match
        # carrying an upstream result) needs reported_by/reported_at; the DB
        # CheckConstraints don't require them, but the model invariants do, and
        # standings/audit read them. Scheduled fixtures leave both null.
        completed = pm.status == Match.Status.COMPLETED
        new_objs.append(
            Match(
                stage=stage,
                sequence=pm.sequence,
                code=code,
                home_team=home,
                away_team=away,
                is_bye=pm.is_bye,
                status=pm.status,
                home_goals=pm.home_goals,
                away_goals=pm.away_goals,
                home_points=pm.home_points,
                away_points=pm.away_points,
                scheduled_start=_parse_dt(pm.scheduled_start, tournament.timezone),
                duration=_parse_duration(pm.duration),
                venue=venue_by_name.get(pm.venue_name),
                stage_round=sr,
                group=pm.group,
                version=0,
                reported_by=actor if completed else None,
                reported_at=now if completed else None,
                external_ref=ext,
            )
        )
        n_create += 1
    Match.objects.bulk_create(new_objs, batch_size=500)

    _sync_match_referees(plan, stage_by_key, referee_by_name)

    result.created = {"matches": n_create}
    result.updated = {"matches": n_update}
    result.skipped = {"matches": n_skip}
    result.tournament_slug = tournament.slug
    return result
