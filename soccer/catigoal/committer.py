"""Write a Plan. The caller (``soccer.catigoal.service.run``) holds the transaction and the
tournament lock it was planned under.

Parents go through get_or_create; new matches are bulk_created and only rows
whose fields moved are saved, so audit and optimistic-lock versioning apply.
Bookkeeping-only changes (``external_ref``) go through QuerySet.update(): no
version bump and no ``updated_at`` touch; the change is logged by hand.
"""

import datetime
import zoneinfo
from collections import Counter, defaultdict
from dataclasses import dataclass

from django.utils import timezone as djtz

from core.activity.audit import log_change, log_created, log_updated, updated_changes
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
from soccer.catigoal.plan import Action, ImportWarning, Plan
from soccer.catigoal.stages import ROUND_ROBIN, SINGLE_ELIM, SWISS
from soccer.match_numbers import assign_numbers
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, MatchReferee, SoccerStageConfig
from soccer.models.config import SOCCER_LEAGUE_APP

_CONFIG_FIELD = {SWISS: "swiss_rounds", ROUND_ROBIN: "rr_legs", SINGLE_ELIM: "se_bracket_size"}


class ImportConflict(Exception):
    """The target tournament is not this CatiGoal import (or lives in another region)."""


@dataclass
class ImportResult:
    plan: Plan
    created: dict
    updated: dict
    skipped: dict
    warnings: list  # ImportWarning, for what shows only while writing
    tournament_slug: str  # local slug; may differ from the CatiGoal code after a rename
    new_locations: list  # names of the rooms the entries created


def _feed_ref(match_external_ref):
    """What the last import recorded of a match's feed row; empty for a match added here."""
    return (match_external_ref or {}).get("catigoal") or {}


def _catigoal_number(match_external_ref):
    return _feed_ref(match_external_ref).get("number")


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
    """Create the stage's SoccerStageConfig from the planned value.

    An existing one is the host's: a refresh only raises ``swiss_rounds`` to cover the rounds
    the feed has.
    """
    field_name = _CONFIG_FIELD.get(ps.stage_type)
    if field_name is None:
        return
    value = getattr(ps, field_name) or (2 if ps.stage_type == SINGLE_ELIM else 1)
    config, created = SoccerStageConfig.objects.get_or_create(
        stage=stage, defaults={field_name: value}
    )
    if created or ps.stage_type != SWISS or config.swiss_rounds is None:
        return
    if config.swiss_rounds < value:
        config.swiss_rounds = value
        config.save(update_fields=["swiss_rounds"])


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


def _save_tournament(plan, params, actor):
    """Update the tournament of an earlier import, else create it; never adopt a foreign slug."""
    pt = plan.tournament
    # Persisted so a one-click refresh reproduces the host's import choices.
    cat_ref = {
        "slug": pt.slug.upper(),
        "default_country": params.default_country or "",
        "import_scores": params.import_scores,
    }
    tournament = pt.row
    if tournament is None:
        if Tournament.objects.filter(slug=pt.slug).exists():
            raise ImportConflict(
                f"A tournament with slug {pt.slug!r} already exists and is not a "
                f"CatiGoal import of {cat_ref['slug']!r}; refusing to merge into it."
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
        return tournament

    update_fields = []
    if tournament.timezone != pt.timezone:
        tournament.timezone = pt.timezone
        update_fields.append("timezone")
    external_ref = tournament.external_ref or {}
    merged = {**external_ref.get("catigoal", {}), **cat_ref}
    if merged != external_ref.get("catigoal"):
        tournament.external_ref = {**external_ref, "catigoal": merged}
        update_fields.append("external_ref")
    if update_fields:
        tournament.save(update_fields=update_fields)
    return tournament


def _sync_leagues(plan, params, tournament):
    """``{feed abbrev: League}``."""
    points = dict(
        points_win=params.points_win,
        points_draw=params.points_draw,
        points_loss=params.points_loss,
    )
    leagues = {}
    for pl in plan.leagues:
        # League.save() uppercases abbrev, so query in upper case on re-import.
        abbrev_upper = pl.abbrev.upper()
        lg, created = League.objects.get_or_create(
            tournament=tournament,
            abbrev=abbrev_upper,
            defaults=dict(name=pl.name, order=pl.order, league_type=League.Type.SOCCER, **points),
        )
        if not created and lg.league_type != League.Type.SOCCER:
            # league_type is fixed at creation: converting would orphan the other app's stages.
            raise ImportConflict(
                f"League {abbrev_upper!r} already exists as a {lg.get_league_type_display()} "
                f"league; refusing to import CatiGoal soccer data into it."
            )
        if not created and any(getattr(lg, name) is None for name in points):
            for name, value in points.items():
                setattr(lg, name, value)
            lg.save(update_fields=[*points])
        leagues[pl.abbrev] = lg
    return leagues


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
                f"Stage {ps.name!r} of league {lg.abbrev!r} is not a soccer stage."
            )
        taken.add(stage.order)
        stage_by_key[ps.key] = stage
        _ensure_soccer_config(stage, ps)
        if ps.stage_type == SWISS:
            for idx in ps.stage_round_indexes:
                sr, _ = StageRound.objects.get_or_create(
                    stage=stage, index=idx, defaults={"paired_at": djtz.now()}
                )
                round_by_stage_idx[(stage.pk, idx)] = sr
    return stage_by_key, round_by_stage_idx


def _official_roles(referee_pks):
    """``{referee pk: role}`` of a feed row's officials: the first is the main referee."""
    main, assistant = MatchReferee.Role.MAIN, MatchReferee.Role.ASSISTANT
    return {pk: assistant if i else main for i, pk in enumerate(dict.fromkeys(referee_pks))}


def _sync_match_referees(syncs, actor):
    """Apply what the feed changed in the officials of ``syncs``: ``(match, want, before)`` rows,
    the feed's ``{referee pk: role}`` now and at the last import (``None``: not recorded).

    Only the feed's own changes are applied. An assignment made here stays, a pinned one is
    never touched, and an official taken off here is not put back. Bulk writes on purpose:
    MatchReferee.clean() checks availability/eligibility rows the import never creates.
    Returns the pks of the matches whose officials changed.
    """
    syncs = [(match, want, before) for match, want, before in syncs if want != before]
    existing = defaultdict(dict)
    for mr in MatchReferee.objects.filter(match__in=[match for match, _, _ in syncs]):
        existing[mr.match_id][mr.referee_id] = mr

    to_create, to_update, to_delete = [], [], []
    old_roles = {}
    for match, want, before in syncs:
        current, before = existing[match.pk], before or {}
        dropped = [
            mr for pk, mr in current.items() if pk in before and pk not in want and not mr.pinned
        ]
        to_delete += dropped
        # A main referee chosen here stays the only one.
        main_here = any(
            mr.role == MatchReferee.Role.MAIN and (mr.pinned or pk not in want)
            for pk, mr in current.items()
            if mr not in dropped
        )
        for pk, role in want.items():
            if role == before.get(pk):
                continue
            if main_here:
                role = MatchReferee.Role.ASSISTANT
            mr = current.get(pk)
            if mr is None:
                if pk not in before:
                    to_create.append(MatchReferee(match=match, referee_id=pk, role=role))
            elif mr.role != role and not mr.pinned:
                old_roles[mr.pk] = mr.role
                mr.role = role
                to_update.append(mr)

    if to_delete:
        MatchReferee.objects.filter(pk__in=[mr.pk for mr in to_delete]).delete()
    if to_create:
        MatchReferee.objects.bulk_create(to_create, batch_size=500)
        log_created(to_create, actor=actor)
    if to_update:
        MatchReferee.objects.bulk_update(to_update, ["role"], batch_size=500)
        log_updated(
            to_update,
            actor=actor,
            changes_for=lambda mr: {"role": [old_roles[mr.pk], str(mr.role)]},
        )
    return {mr.match_id for mr in (*to_create, *to_update, *to_delete)}


def _sync_teams(plan, league_by_abbrev):
    """``{CatiGoal id: Team}``."""
    teams = {}
    for pt in plan.teams:
        teams[pt.catigoal_id], _ = Team.objects.get_or_create(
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
    return teams


def _sync_fields(plan, tournament):
    """``{name: Field}``."""
    fields = {}
    for pv in plan.fields:
        clash = (
            Field.objects.filter(tournament=tournament, name=pv.name)
            .exclude(group=Field.Group.SOCCER)
            .first()
        )
        if clash is not None:
            raise ImportConflict(
                f"The field {pv.name!r} has the name of a location in "
                f"{clash.get_group_display()}; rename that location on the Fields & rooms page "
                "and import again."
            )
        fields[pv.name], _ = Field.objects.get_or_create(
            tournament=tournament,
            name=pv.name,
            group=Field.Group.SOCCER,
            defaults=dict(short_name=pv.short_name),
        )
    return fields


def commit_plan(plan, params, *, actor):
    tournament = _save_tournament(plan, params, actor)
    leagues = _sync_leagues(plan, params, tournament)
    stages, rounds = _sync_stages(plan, leagues)
    teams = _sync_teams(plan, leagues)
    fields = _sync_fields(plan, tournament)
    for pe in plan.stage_entries:
        StageEntry.objects.get_or_create(
            stage=stages[pe.stage_key],
            team=teams[pe.catigoal_team_id],
            defaults={"group": pe.group},
        )
    matches = _MatchSync(tournament, stages, rounds, teams, fields, actor)
    matches.run(plan)

    known = set(Field.objects.filter(tournament=tournament).values_list("pk", flat=True))
    warnings = []
    events = _sync_events(plan, tournament, teams, warnings)
    # An entry naming a place this tournament has no location for adds it as a room.
    new_locations = list(
        Field.objects.filter(tournament=tournament)
        .exclude(pk__in=known)
        .order_by("pk")
        .values_list("name", flat=True)
    )

    counts = matches.counts
    return ImportResult(
        plan=plan,
        created={"matches": counts[Action.CREATE], "events": events["created"]},
        updated={"matches": counts[Action.UPDATE], "events": events["updated"]},
        skipped={
            "matches": counts[Action.SKIP],
            "events": events["unchanged"] + events["conflict"],
        },
        warnings=warnings,
        tournament_slug=tournament.slug,
        new_locations=new_locations,
    )


class _MatchSync:
    """The matches and their officials, on the rows the import already has."""

    def __init__(self, tournament, stages, rounds, teams, fields, actor):
        self.tournament = tournament
        self.stages, self.rounds, self.teams, self.fields = stages, rounds, teams, fields
        self.actor = actor
        self.zone = zoneinfo.ZoneInfo(tournament.timezone)
        self.now = djtz.now()
        self.counts = Counter()
        self.official_syncs = []  # the rows of ``_sync_match_referees``
        self.unchanged = set()  # pks counted as SKIP that a change of officials promotes
        self.round_codes = set(
            Match.objects.filter(
                tournament=tournament, stage__stage_type=STAGE_TYPE_SINGLE_ELIM
            ).values_list("code", flat=True)
        )

    def run(self, plan):
        referee_pks = {
            (pr.first_name, pr.last_name): people.referee_by_name(
                self.tournament, pr.first_name, pr.last_name
            ).pk
            for pr in plan.referees
        }
        new = []
        for pm in plan.matches:
            action = pm.action
            officials = {} if pm.is_bye else _official_roles(referee_pks[n] for n in pm.referees)
            if action == Action.CREATE:
                new.append(self._new(pm, officials))
            elif action == Action.UPDATE:
                action = self._update(pm, officials)
            self.counts[action] += 1
        self._create(new)

        # Officials live in MatchReferee, so a referee-only change updates the row
        # without touching Match.version.
        promoted = len(self.unchanged & _sync_match_referees(self.official_syncs, self.actor))
        self.counts[Action.UPDATE] += promoted
        self.counts[Action.SKIP] -= promoted

    def _fixture(self, pm):
        return dict(
            home_team=self.teams.get(pm.home_team_cid),
            away_team=self.teams.get(pm.away_team_cid),
            scheduled_start=pm.scheduled_start and pm.scheduled_start.replace(tzinfo=self.zone),
            duration=pm.duration,
            field=self.fields.get(pm.field_name),
            group=pm.group,
            stage_round=self.rounds.get((self.stages[pm.stage_key].pk, pm.stage_round_index)),
        )

    def _result(self, pm):
        # Model invariants (not the DB) require reporter fields on completed rows.
        completed = pm.status == Match.Status.COMPLETED
        return dict(
            status=pm.status,
            home_goals=pm.home_goals,
            away_goals=pm.away_goals,
            home_points=pm.home_points,
            away_points=pm.away_points,
            reported_by=self.actor if completed else None,
            reported_at=self.now if completed else None,
        )

    def _external_ref(self, pm, **officials):
        slug = self.tournament.external_ref["catigoal"]["slug"]
        ref = {"slug": slug, "number": pm.sequence, "last_published": pm.last_published}
        return {"catigoal": {**ref, **officials}}

    def _update(self, pm, officials) -> Action:
        """Bring a match up to the feed; SKIP when nothing but the bookkeeping changed."""
        # Lock the row: live scoring writes via the match CAS path, not the tournament lock.
        obj = (
            Match.objects.select_for_update()
            .filter(stage=self.stages[pm.stage_key], sequence=pm.sequence)
            .first()
        )
        if obj is None:
            # Moved into a stage rename adoption could not resolve; never duplicate it.
            return Action.SKIP
        before = _feed_ref(obj.external_ref).get("referees")
        if obj.status == Match.Status.SCHEDULED and not obj.is_bye and not pm.is_bye:
            incoming = self._fixture(pm)
            if pm.status == Match.Status.COMPLETED:
                incoming |= self._result(pm)
            self.official_syncs.append(
                (obj, officials, None if before is None else _official_roles(before))
            )
            ext = self._external_ref(pm, referees=list(officials))
        else:
            # A result played here is ours: only an unplayed fixture takes the feed's fields.
            # The officials stay as they are, and so does their record.
            incoming = {}
            ext = self._external_ref(pm, **({} if before is None else {"referees": before}))
        if _apply_changes(obj, incoming):
            # An import only updates the working values; the published snapshot stays
            # (P-5), so a changed match reads "published, with unpublished changes".
            obj.external_ref = ext
            obj.save(update_fields=[*incoming, "external_ref"])
            return Action.UPDATE
        # Bookkeeping only: save() would bump version and 409 a referee app's submission.
        if obj.external_ref != ext:
            Match.objects.filter(pk=obj.pk).update(external_ref=ext)
            log_change(obj, actor=self.actor, changes=updated_changes(obj, external_ref=ext))
        self.unchanged.add(obj.pk)
        return Action.SKIP

    def _new(self, pm, officials) -> Match:
        stage = self.stages[pm.stage_key]
        prefix = f"{stage.league.abbrev}#{stage.order}"
        code = f"{prefix}:{pm.sequence:02d}" + (":BYE" if pm.is_bye else "")
        # The final and the third-place match carry the code of a bracket planned here.
        if pm.round_label and f"{prefix}:{pm.round_label}" not in self.round_codes:
            code = f"{prefix}:{pm.round_label}"
        match = Match(
            stage=stage,
            tournament_id=self.tournament.pk,
            sequence=pm.sequence,
            code=code,
            is_bye=pm.is_bye,
            version=0,
            external_ref=self._external_ref(pm, referees=list(officials)),
            # CatiGoal's feed is published: imported matches arrive published.
            visibility=Visibility.PUBLISHED,
            published_at=self.now,
            **self._fixture(pm),
            **self._result(pm),
        )
        match.fix_duration()
        # Without the referees: the officials are synced after the rows exist, and an import
        # must not read as an unpublished change. A snapshot without them is not compared on
        # them, and the referee notices read the live assignments (``soccer.publish.snapshot``).
        match.published_snapshot = {
            k: v for k, v in match.publish_snapshot().items() if k != "referees"
        }
        self.official_syncs.append((match, officials, {}))
        return match

    def _create(self, matches):
        if matches:
            # bulk_create skips Match.clean: a run keeps its code when its league is renamed, so
            # a soccer league that took the old code must not import a match onto it.
            held = RescueRun.first_code_held(self.tournament.pk, [m.code for m in matches])
            if held is not None:
                raise ImportConflict(
                    f"Match code {held!r} is held by a Rescue run of this tournament; "
                    "rename the league and import again."
                )
            assign_numbers(matches, self.tournament.pk)
        Match.objects.bulk_create(matches, batch_size=500)
        log_created(matches, actor=self.actor)


def _sync_events(plan, tournament, team_by_cid, warnings):
    """Interview entries as draft team events (#435); hand-edited ones are left and listed."""
    counts = Counter()
    zone = zoneinfo.ZoneInfo(tournament.timezone)
    for pe in plan.events:
        if pe.action == Action.SKIP:
            counts["unchanged"] += 1
            continue
        starts_at = pe.starts_at.replace(tzinfo=zone)
        length = pe.duration or datetime.timedelta(minutes=15)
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
            ref={"slug": plan.tournament.slug.upper(), "last_published": pe.last_published},
        )
        counts[outcome] += 1
        if outcome == "conflict":
            warnings.append(
                ImportWarning(
                    "event_hand_edited",
                    f"Calendar item {pe.name!r} (CatiGoal entry {pe.number}) was edited here since the "
                    "last import, so the feed's change was not applied.",
                )
            )
    return counts
