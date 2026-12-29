"""Apply a Plan in one transaction.

Parents go through get_or_create; new matches are bulk_created and only rows
whose fields moved are saved, so audit and optimistic-lock versioning apply.
Bookkeeping-only changes (``external_ref``) go through QuerySet.update(): no
version bump and no ``updated_at`` touch; the change is logged by hand.
"""

import datetime
import zoneinfo
from collections import defaultdict
from dataclasses import dataclass, field

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone as djtz
from django.utils.translation import gettext as _

from core.activity.audit import created_changes, log_bulk, log_change, updated_changes
from core.archive import TournamentArchived, lock_tournament
from core.models import (
    Field,
    League,
    Stage,
    StageEntry,
    StageRound,
    Team,
    Tournament,
    TournamentMembership,
)
from core.people import service as people
from core.regions import region_for_country
from core.team_events.catigoal import write_imported_event
from core.visibility import Visibility
from rescue.models import RescueRun
from soccer.catigoal.dto import parse_duration
from soccer.catigoal.plan import FIELD_NOT_USABLE, Action, ImportWarning, field_not_usable_message
from soccer.catigoal.stages import ROUND_ROBIN, SINGLE_ELIM, SWISS
from soccer.match_numbers import assign_numbers
from soccer.models import Match, MatchReferee, SoccerStageConfig
from soccer.models.config import SOCCER_LEAGUE_APP
from soccer.publish.snapshot import snapshot_of

_CONFIG_FIELD = {SWISS: "swiss_rounds", ROUND_ROBIN: "rr_legs", SINGLE_ELIM: "se_bracket_size"}


class ImportConflict(Exception):
    """The target tournament is not this CatiGoal import (or lives in another region)."""


@dataclass
class ImportResult:
    created: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)  # ImportWarning, for what the plan missed
    tournament_slug: str = ""  # local slug; may differ from the CatiGoal code after a rename
    new_locations: list = field(default_factory=list)  # names of the rooms the entries created


def _parse_dt(value, tzname):
    if not value:
        return None
    return datetime.datetime.fromisoformat(value).replace(tzinfo=zoneinfo.ZoneInfo(tzname))


def _catigoal_number(match_external_ref):
    return ((match_external_ref or {}).get("catigoal") or {}).get("number")


def _apply_changes(obj, values):
    """Set ``values`` on ``obj``; whether any stored column moved (FKs compare by id)."""
    changed = False
    for name, value in values.items():
        attname = Match._meta.get_field(name).attname
        before = getattr(obj, attname)
        setattr(obj, name, value)
        changed |= getattr(obj, attname) != before
    return changed


def _ensure_soccer_config(stage, ps):
    """Create or resync the stage's SoccerStageConfig from the planned value."""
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
    """The local stage a feed rename turned into ``ps``, or None.

    Adopt only when unambiguous: every planned feed number present locally lives
    in one stage of the league, whose name left the feed and whose type is unchanged.
    """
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
    """Find by CatiGoal identity or create; refuse a foreign slug owner or another region."""
    pt = plan.tournament
    # Persisted so a one-click refresh reproduces the host's import choices.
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
                _(
                    "A tournament with slug %(slug)s already exists and is not a CatiGoal import "
                    "of %(code)s; refusing to merge into it."
                )
                % {"slug": repr(pt.slug), "code": repr(cat_slug)}
            )
        tournament = Tournament.objects.create(
            slug=pt.slug,
            name=pt.name,
            region=params.region_slug,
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
                user=actor, tournament=tournament, defaults={"role": TournamentMembership.Role.HOST}
            )
    elif tournament.region != params.region_slug:
        raise ImportConflict(
            _(
                "CatiGoal tournament %(code)s already exists in a different region; re-import it "
                "from that region."
            )
            % {"code": repr(cat_slug)}
        )
    # Checked under the row lock: the CLI and both web entry points all land here.
    try:
        tournament = lock_tournament(tournament.pk)
    except TournamentArchived as exc:
        raise ImportConflict(
            _("Tournament %(slug)s is archived and read-only; unarchive it first.")
            % {"slug": repr(tournament.slug)}
        ) from exc

    update_fields = []
    if tournament.timezone != pt.timezone:
        tournament.timezone = pt.timezone  # fixtures below are parsed with it
        update_fields.append("timezone")
    external_ref = tournament.external_ref or {}
    merged = {**external_ref.get("catigoal", {}), **cat_ref}
    if merged != external_ref.get("catigoal"):
        tournament.external_ref = {**external_ref, "catigoal": merged}
        update_fields.append("external_ref")
    if update_fields:
        tournament.save(update_fields=update_fields)
    return tournament


def _sync_stages(plan, league_by_abbrev):
    """Match stages by (league, name); ``ps.order`` is advisory.

    Existing stages are never renumbered (match codes embed the order): a name
    miss first checks for a feed rename, otherwise appends on the next free order.
    """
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
                league=lg,
                name=ps.name,
                order=order,
                league_app=SOCCER_LEAGUE_APP,
                stage_type=ps.stage_type,
            )
        if stage.league_app != SOCCER_LEAGUE_APP:
            # bulk_create skips Match.clean, which keeps matches on soccer stages.
            raise ImportConflict(
                _("Stage %(stage)s of league %(league)s is not a soccer stage.")
                % {"stage": repr(ps.name), "league": repr(lg.abbrev)}
            )
        taken.add(stage.order)
        stage_by_key[ps.key] = stage
        _ensure_soccer_config(stage, ps)
        if ps.stage_type == SWISS:
            for idx in ps.stage_round_indexes:
                sr, _created = StageRound.objects.get_or_create(
                    stage=stage, index=idx, defaults={"paired_at": djtz.now()}
                )
                round_by_stage_idx[(stage.pk, idx)] = sr
    return stage_by_key, round_by_stage_idx


def _sync_match_referees(plan, stage_by_key, referee_by_name, actor):
    """Diff each match's officials against the feed (first = main, rest assistants).

    Bulk writes on purpose: MatchReferee.clean() checks availability/eligibility
    rows the import never creates. Byes get no officials. Returns the pks of the
    matches whose officials changed.
    """
    stage_pks = {stage.pk for stage in stage_by_key.values()}
    match_by_key = {
        (m.stage_id, m.sequence): m
        for m in Match.objects.filter(stage_id__in=stage_pks).select_related("stage__league")
    }
    match_by_pk = {m.pk: m for m in match_by_key.values()}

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
    changed = set()
    old_roles = {}
    for match_pk, want in desired.items():
        current = existing.get(match_pk, {})
        if {ref_pk: mr.role for ref_pk, mr in current.items()} != want:
            changed.add(match_pk)
        to_delete += [mr.pk for ref_pk, mr in current.items() if ref_pk not in want]
        for ref_pk, role in want.items():
            mr = current.get(ref_pk)
            if mr is None:
                to_create.append(
                    MatchReferee(match=match_by_pk[match_pk], referee_id=ref_pk, role=role)
                )
            elif mr.role != role:
                old_roles[mr.pk] = mr.role
                mr.role = role
                to_update.append(mr)

    if to_delete:
        MatchReferee.objects.filter(pk__in=to_delete).delete()
    if to_create:
        MatchReferee.objects.bulk_create(to_create, batch_size=500)
        log_bulk(to_create, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)
    if to_update:
        MatchReferee.objects.bulk_update(to_update, ["role"], batch_size=500)
        log_bulk(
            to_update,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes_for=lambda mr: {"role": [old_roles[mr.pk], str(mr.role)]},
        )
    return changed


@transaction.atomic
def commit_plan(plan, params, *, actor):
    cat_slug = params.slug or plan.tournament.slug.upper()
    tournament = _resolve_tournament(plan, params, actor, cat_slug)

    # League.save() uppercases abbrev, so query in upper case on re-import.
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
        if not created and lg.league_type != League.Type.SOCCER:
            # league_type is fixed at creation: converting would orphan the other app's stages.
            raise ImportConflict(
                _(
                    "League %(league)s already exists as a %(sport)s league; refusing to import "
                    "CatiGoal soccer data into it."
                )
                % {"league": repr(abbrev_upper), "sport": lg.get_league_type_display()}
            )
        if not created and (
            lg.points_win is None or lg.points_draw is None or lg.points_loss is None
        ):
            lg.points_win = params.points_win
            lg.points_draw = params.points_draw
            lg.points_loss = params.points_loss
            lg.save(update_fields=["points_win", "points_draw", "points_loss"])
        league_by_abbrev[pl.abbrev] = lg
    stage_by_key, round_by_stage_idx = _sync_stages(plan, league_by_abbrev)

    team_by_cid = {}
    for pt in plan.teams:
        team_by_cid[pt.catigoal_id], _created = Team.objects.get_or_create(
            league=league_by_abbrev[pt.league_abbrev],
            external_ref__catigoal__id=pt.catigoal_id,
            defaults=dict(
                name=pt.name,
                regions=[region] if (region := region_for_country(pt.country)) else [],
                external_ref={
                    "catigoal": {"id": pt.catigoal_id, "affiliation_raw": pt.affiliation_raw}
                },
            ),
        )
    field_by_name = {}
    for pv in plan.fields:
        clash = (
            Field.objects.filter(tournament=tournament, name=pv.name)
            .exclude(group=Field.Group.SOCCER)
            .first()
        )
        if clash is not None:
            raise ImportConflict(
                _(
                    "The field %(field)s has the name of a location in %(group)s; rename that "
                    "location on %(page)s and import again."
                )
                % {
                    "field": repr(pv.name),
                    "group": clash.get_group_display(),
                    "page": clash.rename_page,
                }
            )
        field_by_name[pv.name], _created = Field.objects.get_or_create(
            tournament=tournament,
            name=pv.name,
            group=Field.Group.SOCCER,
            defaults=dict(short_name=pv.short_name),
        )
    for pe in plan.stage_entries:
        StageEntry.objects.get_or_create(
            stage=stage_by_key[pe.stage_key],
            team=team_by_cid[pe.catigoal_team_id],
            defaults={"group": pe.group},
        )
    referee_by_name = {
        (pr.first_name, pr.last_name): people.referee_by_name(
            tournament, pr.first_name, pr.last_name
        )
        for pr in plan.referees
    }

    usable_field_pks = {}  # league pk -> pks of its Field.usable_by fields
    new_objs = []
    warnings = []
    bookkeeping_only = set()  # pks counted as SKIP that a referee change may promote
    counts = {Action.CREATE: 0, Action.UPDATE: 0, Action.SKIP: 0}
    now = djtz.now()
    for pm in plan.matches:
        if pm.action == Action.SKIP:
            counts[Action.SKIP] += 1
            continue
        stage = stage_by_key[pm.stage_key]
        completed = pm.status == Match.Status.COMPLETED
        league = stage.league
        pitch = field_by_name.get(pm.field_name)
        # Never place a match on a field its league may not use. The plan already unset
        # the ones it saw; this catches a field restricted after the plan's snapshot.
        refused = pitch is not None and pitch.pk not in _usable_field_pks(league, usable_field_pks)
        if refused:
            pitch = None
        fixture = dict(
            home_team=team_by_cid.get(pm.home_team_cid),
            away_team=team_by_cid.get(pm.away_team_cid),
            scheduled_start=_parse_dt(pm.scheduled_start, tournament.timezone),
            duration=parse_duration(pm.duration),
            field=pitch,
            group=pm.group,
            stage_round=round_by_stage_idx.get((stage.pk, pm.stage_round_index)),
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
        ref = {"slug": cat_slug, "number": pm.sequence, "last_published": pm.last_published}
        ext = {"catigoal": ref}
        if pm.action == Action.UPDATE:
            # Lock the row: live scoring writes via the match CAS path, not the tournament lock.
            obj = (
                Match.objects.select_for_update().filter(stage=stage, sequence=pm.sequence).first()
            )
            if obj is None:
                # Moved into a stage rename adoption could not resolve; never duplicate it.
                counts[Action.SKIP] += 1
                continue
            # A result played here is ours: only an unplayed fixture takes the feed's fields.
            incoming = {}
            if obj.status == Match.Status.SCHEDULED and not obj.is_bye and not pm.is_bye:
                incoming = {**fixture, **(result if completed else {})}
                if refused:
                    warnings.append(_field_refused(pm, league))
            if _apply_changes(obj, incoming):
                # An import only updates the working values; the published snapshot stays
                # (P-5), so a changed match reads "published, with unpublished changes".
                obj.external_ref = ext
                obj.save(update_fields=[*incoming, "external_ref"])
                counts[Action.UPDATE] += 1
                continue
            # Bookkeeping only: save() would bump version and 409 a referee app's submission.
            if obj.external_ref != ext:
                Match.objects.filter(pk=obj.pk).update(external_ref=ext)
                log_change(
                    obj,
                    action=LogEntry.Action.UPDATE,
                    actor=actor,
                    changes=updated_changes(obj, external_ref=ext),
                )
            bookkeeping_only.add(obj.pk)
            counts[Action.SKIP] += 1
            continue
        if refused:
            warnings.append(_field_refused(pm, league))
        code = f"{stage.league.abbrev}#{stage.order}:{pm.sequence:02d}" + (
            ":BYE" if pm.is_bye else ""
        )
        imported = Match(
            stage=stage,
            tournament_id=stage.league.tournament_id,
            sequence=pm.sequence,
            code=code,
            is_bye=pm.is_bye,
            version=0,
            external_ref=ext,
            # CatiGoal's feed is published: imported matches arrive published.
            visibility=Visibility.PUBLISHED,
            published_at=djtz.now(),
            **fixture,
            **result,
        )
        imported.fix_duration()
        # Without the referees: the officials are synced after the rows exist, and an import
        # must not read as an unpublished change. A snapshot without them is not compared on
        # them, and the referee notices read the live assignments (``soccer.publish.snapshot``).
        imported.published_snapshot = {
            k: v for k, v in snapshot_of(imported).items() if k != "referees"
        }
        new_objs.append(imported)
        counts[Action.CREATE] += 1
    if new_objs:
        # bulk_create skips Match.clean: a run keeps its code when its league is renamed, so
        # a soccer league that took the old code must not import a match onto it.
        held = RescueRun.first_code_held(tournament.pk, [m.code for m in new_objs])
        if held is not None:
            raise ImportConflict(
                _(
                    "Match code %(match)s is held by a Rescue run of this tournament; rename the "
                    "league and import again."
                )
                % {"match": repr(held)}
            )
        assign_numbers(new_objs, tournament.pk)
    Match.objects.bulk_create(new_objs, batch_size=500)
    log_bulk(new_objs, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)

    # Officials live in MatchReferee, so a referee-only change updates the row
    # without touching Match.version.
    promoted = len(
        bookkeeping_only & _sync_match_referees(plan, stage_by_key, referee_by_name, actor)
    )
    counts[Action.UPDATE] += promoted
    counts[Action.SKIP] -= promoted

    known = set(Field.objects.filter(tournament=tournament).values_list("pk", flat=True))
    event_counts = _sync_events(plan, tournament, team_by_cid, cat_slug, warnings)
    # An entry naming a place this tournament has no location for adds it as a room.
    new_locations = list(
        Field.objects.filter(tournament=tournament)
        .exclude(pk__in=known)
        .order_by("pk")
        .values_list("name", flat=True)
    )

    return ImportResult(
        created={"matches": counts[Action.CREATE], "events": event_counts["created"]},
        updated={"matches": counts[Action.UPDATE], "events": event_counts["updated"]},
        skipped={
            "matches": counts[Action.SKIP],
            "events": event_counts["unchanged"] + event_counts["conflict"],
        },
        warnings=warnings,
        tournament_slug=tournament.slug,
        new_locations=new_locations,
    )


def _sync_events(plan, tournament, team_by_cid, cat_slug, warnings):
    """Interview entries as draft team events (#435); hand-edited ones are left and listed."""
    counts = defaultdict(int)
    for pe in plan.events:
        if pe.action == Action.SKIP:
            counts["unchanged"] += 1
            continue
        starts_at = _parse_dt(pe.starts_at, tournament.timezone)
        length = parse_duration(pe.duration) or datetime.timedelta(minutes=15)
        leagues = (
            list(tournament.leagues.filter(abbrev__iexact=pe.league_abbrev))
            if pe.league_abbrev
            else []
        )
        outcome = write_imported_event(
            tournament,
            number=pe.number,
            name=pe.name,
            starts_at=starts_at,
            ends_at=starts_at + length,
            place=pe.place,
            leagues=leagues,
            teams=[team_by_cid[cid] for cid in pe.team_cids if cid in team_by_cid],
            ref={"slug": cat_slug, "last_published": pe.last_published},
        )
        counts[outcome] += 1
        if outcome == "conflict":
            warnings.append(
                ImportWarning(
                    "event_hand_edited",
                    _(
                        "Calendar item %(name)s (CatiGoal entry %(number)s) was edited here since "
                        "the last import, so the feed's change was not applied."
                    )
                    % {"name": repr(pe.name), "number": pe.number},
                )
            )
    return counts


def _usable_field_pks(league, cache):
    if league.pk not in cache:
        cache[league.pk] = set(Field.usable_by(league).values_list("pk", flat=True))
    return cache[league.pk]


def _field_refused(pm, league):
    return ImportWarning(
        FIELD_NOT_USABLE, field_not_usable_message(pm.sequence, league.abbrev, pm.field_name)
    )
