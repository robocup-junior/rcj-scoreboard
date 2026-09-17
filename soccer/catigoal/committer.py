"""Apply a Plan to the database in one transaction.

Parents (tournament, leagues, stages, teams, venues, entries, referees) go
through get_or_create; matches are bulk_created, with per-row save() only
for the changed slice so audit + optimistic-lock versioning still apply.
"""

import datetime
import zoneinfo
from collections import defaultdict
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

_CONFIG_FIELD = {SWISS: "swiss_rounds", ROUND_ROBIN: "rr_legs", SINGLE_ELIM: "se_bracket_size"}


class ImportConflict(Exception):
    """The planned slug belongs to a tournament that is not this CatiGoal import
    (hand-built, other source or other region); refusing to merge into it."""


@dataclass
class ImportResult:
    created: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)
    tournament_slug: str = ""  # local slug; may differ from the CatiGoal code after a rename


def _parse_dt(value, tzname):
    if not value:
        return None
    return datetime.datetime.fromisoformat(value).replace(tzinfo=zoneinfo.ZoneInfo(tzname))


def _parse_duration(value):
    if not value:
        return None
    h, m, s = (int(x) for x in value.split(":"))
    return datetime.timedelta(hours=h, minutes=m, seconds=s)


def _catigoal_number(match_external_ref):
    return ((match_external_ref or {}).get("catigoal") or {}).get("number")


def _ensure_soccer_config(stage, ps):
    """Imported stages are first-class soccer stages: persist (and on re-import
    resync) the per-type SoccerStageConfig value the planner derived."""
    field_name = _CONFIG_FIELD.get(ps.stage_type)
    if field_name is None:
        return
    value = getattr(ps, field_name) or (2 if ps.stage_type == SINGLE_ELIM else 1)
    config, created = SoccerStageConfig.objects.get_or_create(
        stage=stage, defaults={field_name: value}
    )
    if not created and getattr(config, field_name) != value:
        setattr(config, field_name, value)
        config.save(update_fields=[field_name])


def _find_renamed_stage(lg, ps, planned_seqs, planned_names):
    """The local stage a feed RENAME turned into `ps`, or None.

    Adopt only when unambiguous: every planned feed number present locally
    lives in ONE stage of the league, that stage's name left the feed, and the
    stage type is unchanged."""
    if not planned_seqs:
        return None
    owner_pks = {
        stage_id
        for stage_id, ext in Match.objects.filter(stage__league=lg).values_list(
            "stage_id", "external_ref"
        )
        if _catigoal_number(ext) in planned_seqs
    }
    if len(owner_pks) != 1:
        return None
    stage = Stage.objects.get(pk=owner_pks.pop())
    if stage.name in planned_names or stage.stage_type != ps.stage_type:
        return None
    return stage


def _resolve_tournament(plan, params, actor, cat_slug):
    """Find (by CatiGoal identity) or create the tournament, refusing to merge
    into a foreign slug owner or a tournament imported into another region."""
    pt = plan.tournament
    region = Region.objects.get(slug=params.region_slug)
    # Persisted alongside the tournament so a one-click refresh reproduces the
    # host's import choices.
    cat_ref = {
        "slug": cat_slug,
        "source_url": pt.source_url,
        "header_type": pt.header_type,
        "default_country": params.default_country,
        "import_scores": params.import_scores,
    }
    tournament = Tournament.objects.filter(external_ref__catigoal__slug=cat_slug).first()
    if tournament is None:
        if Tournament.objects.filter(slug=pt.slug).exists():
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
            external_ref={"catigoal": cat_ref},
        )
        # As in TournamentCreateView: a non-superuser creator gets a durable host seat.
        if actor is not None and not actor.is_superuser:
            TournamentMembership.objects.get_or_create(
                user=actor,
                tournament=tournament,
                defaults={"role": TournamentMembership.Role.HOST},
            )
    elif tournament.region_id != region.id:
        raise ImportConflict(
            f"CatiGoal tournament {cat_slug!r} already exists in a different "
            f"region; re-import it from that region."
        )
    tournament = Tournament.objects.select_for_update().get(pk=tournament.pk)

    update_fields = []
    if tournament.timezone != pt.timezone:
        tournament.timezone = pt.timezone  # fixtures below are parsed with it
        update_fields.append("timezone")
    cat = dict((tournament.external_ref or {}).get("catigoal", {}))
    if cat != {**cat, **cat_ref}:
        tournament.external_ref = {
            **(tournament.external_ref or {}),
            "catigoal": {**cat, **cat_ref},
        }
        update_fields.append("external_ref")
    if update_fields:
        tournament.save(update_fields=update_fields)
    return tournament


def _sync_stages(plan, league_by_abbrev):
    """Stage identity is (league, name); ps.order is advisory. Existing stages are
    never renumbered (match codes embed the order), so a name miss first checks
    for a feed rename and otherwise appends on the league's next free order."""
    planned_seqs_by_key = defaultdict(set)
    for pm in plan.matches:
        planned_seqs_by_key[pm.stage_key].add(pm.sequence)
    planned_names_by_league = defaultdict(set)
    for ps in plan.stages:
        planned_names_by_league[ps.league_abbrev].add(ps.name)

    orders_by_league = {}
    stage_by_key, round_by_stage_idx = {}, {}
    for ps in plan.stages:
        lg = league_by_abbrev[ps.league_abbrev]
        taken = orders_by_league.setdefault(
            lg.pk, set(Stage.objects.filter(league=lg).values_list("order", flat=True))
        )
        stage = Stage.objects.filter(league=lg, name=ps.name).first()
        if stage is None:
            stage = _find_renamed_stage(
                lg, ps, planned_seqs_by_key[ps.key], planned_names_by_league[ps.league_abbrev]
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
    return stage_by_key, round_by_stage_idx


def _sync_match_referees(plan, stage_by_key, referee_by_name):
    """Diff each match's officials against the feed (first = main, rest assistants).

    Written with bulk_create/bulk_update on purpose: MatchReferee.clean() checks
    local availability/eligibility rows the import never creates. Byes get no
    officials; names missing from the roster are skipped."""
    stage_pks = {stage.pk for stage in stage_by_key.values()}
    match_by_key = {
        (m.stage_id, m.sequence): m for m in Match.objects.filter(stage_id__in=stage_pks)
    }

    desired = {}  # match_pk -> {referee_pk: role}
    for pm in plan.matches:
        match = match_by_key.get((stage_by_key[pm.stage_key].pk, pm.sequence))
        if match is None or match.is_bye:
            continue
        want = {}
        for i, name in enumerate(pm.referees):
            ref = referee_by_name.get(tuple(name))
            if ref is not None:
                want[ref.pk] = MatchReferee.Role.MAIN if i == 0 else MatchReferee.Role.ASSISTANT
        desired[match.pk] = want

    existing = defaultdict(dict)
    for mr in MatchReferee.objects.filter(match_id__in=desired.keys()):
        existing[mr.match_id][mr.referee_id] = mr

    to_create, to_update, to_delete = [], [], []
    for match_pk, want in desired.items():
        current = existing.get(match_pk, {})
        to_delete += [mr.pk for ref_pk, mr in current.items() if ref_pk not in want]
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
    cat_slug = params.slug or plan.tournament.slug.upper()
    tournament = _resolve_tournament(plan, params, actor, cat_slug)

    # League.save() uppercases abbrev; query with the same case on re-import.
    league_by_abbrev = {}
    for pl in plan.leagues:
        league_by_abbrev[pl.abbrev], _ = League.objects.get_or_create(
            tournament=tournament,
            abbrev=pl.abbrev.upper(),
            defaults=dict(name=pl.name, order=pl.order),
        )
    stage_by_key, round_by_stage_idx = _sync_stages(plan, league_by_abbrev)

    team_by_cid = {}
    for pt in plan.teams:
        team_by_cid[pt.catigoal_id], _ = Team.objects.get_or_create(
            league=league_by_abbrev[pt.league_abbrev],
            external_ref__catigoal__id=pt.catigoal_id,
            defaults=dict(
                name=pt.name,
                country=pt.country,
                external_ref={
                    "catigoal": {"id": pt.catigoal_id, "affiliation_raw": pt.affiliation_raw}
                },
            ),
        )
    venue_by_name = {}
    for pv in plan.venues:
        venue_by_name[pv.name], _ = Venue.objects.get_or_create(
            tournament=tournament, name=pv.name, defaults=dict(short_name=pv.short_name)
        )
    for pe in plan.stage_entries:
        StageEntry.objects.get_or_create(
            stage=stage_by_key[pe.stage_key],
            team=team_by_cid[pe.catigoal_team_id],
            defaults={"group": pe.group},
        )
    referee_by_name = {}
    for pr in plan.referees:
        referee_by_name[(pr.first_name, pr.last_name)], _ = Referee.objects.get_or_create(
            tournament=tournament, first_name=pr.first_name, last_name=pr.last_name
        )

    new_objs = []
    n_create = n_skip = n_update = 0
    now = djtz.now()
    for pm in plan.matches:
        if pm.action == Action.SKIP:
            n_skip += 1
            continue
        stage = stage_by_key[pm.stage_key]
        completed = pm.status == Match.Status.COMPLETED
        fixture = dict(
            home_team=team_by_cid.get(pm.home_team_cid) if pm.home_team_cid else None,
            away_team=team_by_cid.get(pm.away_team_cid) if pm.away_team_cid else None,
            scheduled_start=_parse_dt(pm.scheduled_start, tournament.timezone),
            duration=_parse_duration(pm.duration),
            venue=venue_by_name.get(pm.venue_name),
            group=pm.group,
            stage_round=(
                round_by_stage_idx.get((stage.pk, pm.stage_round_index))
                if pm.stage_round_index
                else None
            ),
        )
        # Model invariants (not the DB) require reporter fields on completed rows.
        result = dict(
            status=pm.status,
            home_goals=pm.home_goals,
            away_goals=pm.away_goals,
            home_points=pm.home_points,
            away_points=pm.away_points,
            reported_by=actor if completed else None,
            reported_at=now if completed else None,
        )
        ext = {
            "catigoal": {
                "slug": cat_slug,
                "number": pm.sequence,
                "last_published": pm.last_published,
            }
        }
        if pm.action == Action.UPDATE:
            # Lock the row: live scoring writes via the match CAS path, not the
            # tournament lock, so a result landed since planning must not be clobbered.
            obj = (
                Match.objects.select_for_update().filter(stage=stage, sequence=pm.sequence).first()
            )
            if obj is None:
                # The feed moved this number into a stage the rename adoption could
                # not resolve; never duplicate a feed number into a second stage.
                n_skip += 1
                continue
            obj.external_ref = ext
            # This app owns a result once played here: only an unplayed scheduled
            # fixture takes the feed's fields (and, with import_scores, its result).
            if obj.status == Match.Status.SCHEDULED and not obj.is_bye and not pm.is_bye:
                for name, value in fixture.items():
                    setattr(obj, name, value)
                if completed:
                    for name, value in result.items():
                        setattr(obj, name, value)
            obj.save()
            n_update += 1
            continue
        code = f"{stage.league.abbrev}#{stage.order}:{pm.sequence:02d}" + (
            ":BYE" if pm.is_bye else ""
        )
        new_objs.append(
            Match(
                stage=stage,
                sequence=pm.sequence,
                code=code,
                is_bye=pm.is_bye,
                version=0,
                external_ref=ext,
                **fixture,
                **result,
            )
        )
        n_create += 1
    Match.objects.bulk_create(new_objs, batch_size=500)

    _sync_match_referees(plan, stage_by_key, referee_by_name)

    return ImportResult(
        created={"matches": n_create},
        updated={"matches": n_update},
        skipped={"matches": n_skip},
        tournament_slug=tournament.slug,
    )
