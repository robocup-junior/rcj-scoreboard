"""Bulk writes (``update()``, ``bulk_create()``) leave one change-log entry per affected row."""

import datetime
import io
import json
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from core.models import League, StageEntry
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.test_auto_seed_views import _ranked_source, _target
from rescue.models import RescueField, RescueRound, RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueMapFactory, RescueRoundFactory
from rescue.tests.test_views import _run_stage
from soccer import scheduling
from soccer.fixtures import generate_round_robin
from soccer.models import Match, MatchReferee
from soccer.services.match_reopen import reopen_match
from soccer.tests.catigoal_fixtures import feed
from soccer.tests.factories import (
    MatchFactory,
    ModuleFactory,
    RefereeFactory,
    RobotFactory,
    make_soccer_stage,
)
from soccer.tests.scheduling_helpers import (
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
)
from soccer.tests.test_catigoal_committer import _import, _republish
from tests.helpers import entry_markers

pytestmark = pytest.mark.django_db


def snapshot():
    """Ids of the existing entries; ``new_entries(before, model)`` reads what came after."""
    return set(LogEntry.objects.values_list("pk", flat=True))


def new_entries(before, model, action=None):
    entries = LogEntry.objects.exclude(pk__in=before).filter(
        content_type=ContentType.objects.get_for_model(model)
    )
    return entries.filter(action=action) if action is not None else entries


def test_reorder_leagues_logs_order_change(host_client, tournament, host):
    leagues = [LeagueFactory(tournament=tournament, order=order) for order in (1, 2, 3)]
    before = snapshot()
    url = reverse("tournament:league_reorder", kwargs={"slug": tournament.slug})
    ordered = [leagues[1], leagues[0], leagues[2]]

    response = host_client.post(
        url,
        data=json.dumps({"ordered_ids": [league.pk for league in ordered]}),
        content_type="application/json",
    )

    assert response.status_code == 204
    entries = new_entries(before, League, LogEntry.Action.UPDATE)
    # leagues[2] keeps order 3, so it gets no entry.
    assert {e.object_pk: e.changes_dict for e in entries} == {
        str(leagues[0].pk): {"order": ["1", "2"]},
        str(leagues[1].pk): {"order": ["2", "1"]},
    }
    assert {e.additional_data["tournament_id"] for e in entries} == {tournament.pk}
    assert {e.actor for e in entries} == {host}


def test_bulk_copy_entries_logs_create_per_entry(host_client, stage, host):
    teams = [TeamFactory(league=stage.league) for _ in range(3)]
    before = snapshot()
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )

    host_client.post(url)

    created = new_entries(before, StageEntry, LogEntry.Action.CREATE)
    assert {e.object_pk for e in created} == {str(e.pk) for e in stage.entries.all()}
    assert {e.changes_dict["team"][1] for e in created} == {str(t.pk) for t in teams}
    assert {tuple(e.changes_dict["stage"]) for e in created} == {("None", str(stage.pk))}
    assert {e.additional_data["tournament_id"] for e in created} == {stage.league.tournament_id}
    assert {e.actor for e in created} == {host}

    host_client.post(url)
    assert new_entries(before, StageEntry, LogEntry.Action.CREATE).count() == 3


def test_first_stage_logs_create_per_entered_team(host_client, league, host):
    teams = TeamFactory.create_batch(3, league=league)
    before = snapshot()
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )

    host_client.post(url, {"name": "Swiss", "stage_type": "swiss", "swiss_rounds": 2})

    stage = league.stages.get()
    created = new_entries(before, StageEntry, LogEntry.Action.CREATE)
    assert sorted(e.object_pk for e in created) == sorted(str(e.pk) for e in stage.entries.all())
    assert len(created) == len(teams)
    assert {e.changes_dict["team"][1] for e in created} == {str(t.pk) for t in teams}
    assert {e.additional_data["tournament_id"] for e in created} == {league.tournament_id}
    assert {e.actor for e in created} == {host}


@pytest.mark.parametrize(
    ("route", "model", "prefix"),
    [("rescue:rounds", RescueRound, "R"), ("rescue:fields", RescueField, "F")],
)
def test_rescue_bulk_add_logs_create_per_row(host_client, tournament, host, route, model, prefix):
    model.objects.create(tournament=tournament, name=prefix + "1")
    before = snapshot()

    response = host_client.post(
        reverse(route, kwargs={"slug": tournament.slug}),
        {"action": "bulk", "prefix": prefix, "count": 3},
    )

    assert response.status_code == 302
    added = model.objects.filter(tournament=tournament).exclude(name=prefix + "1")
    created = new_entries(before, model, LogEntry.Action.CREATE)
    assert sorted(e.object_pk for e in created) == sorted(str(row.pk) for row in added)
    assert {e.changes_dict["name"][1] for e in created} == {prefix + n for n in ("2", "3", "4")}
    assert {e.additional_data["tournament_id"] for e in created} == {tournament.pk}
    assert {e.actor for e in created} == {host}


def test_bulk_copy_does_not_log_a_racing_entry_twice(host_client, stage):
    racer, other = TeamFactory(league=stage.league), TeamFactory(league=stage.league)
    real_bulk_create = StageEntry.objects.bulk_create

    def racing_bulk_create(objs, *args, **kwargs):
        StageEntry.objects.create(stage=stage, team=racer)  # a concurrent manual add
        return real_bulk_create(objs, *args, **kwargs)

    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )
    with patch.object(StageEntry.objects, "bulk_create", side_effect=racing_bulk_create):
        host_client.post(url)

    for team in (racer, other):
        entry = stage.entries.get(team=team)
        creates = LogEntry.objects.get_for_object(entry).filter(action=LogEntry.Action.CREATE)
        assert creates.count() == 1


def test_autoplace_reset_logs_cleared_schedule(tournament, stage):
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    # auditlog renders aware datetimes as naive UTC.
    old_start = str(match.scheduled_start.astimezone(datetime.UTC).replace(tzinfo=None))
    before = snapshot()
    actor = UserFactory()

    # No eligible referee: the match is cleared, then placed again without one.
    scheduling.autoplace_stage(stage, mode="reset", actor=actor)

    (entry,) = [
        e
        for e in new_entries(before, Match, LogEntry.Action.UPDATE)
        if e.changes_dict.get("field", [None, None])[1] == "None"  # the clearing entry
    ]
    assert entry.object_pk == str(match.pk)
    assert entry.changes_dict == {
        "scheduled_start": [old_start, "None"],
        "field": [str(field.pk), "None"],
    }
    assert entry.additional_data["tournament_id"] == tournament.pk
    assert entry.actor == actor


def test_explicit_actor_email_outlives_the_account(tournament):
    from core.activity import who_label
    from core.audit import log_bulk, log_change

    leagues = [LeagueFactory(tournament=tournament) for _ in range(2)]
    actor = UserFactory(email="gone@example.test")
    single = log_change(
        leagues[0], action=LogEntry.Action.UPDATE, actor=actor, changes={"name": ["a", "b"]}
    )
    bulk = log_bulk(
        leagues,
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes_for=lambda _: {"name": ["a", "b"]},
    )
    assert LogEntry.objects.filter(pk__in=[single.pk, *(e.pk for e in bulk)]).count() == 3

    actor.delete()

    for entry in LogEntry.objects.filter(pk__in=[single.pk, *(e.pk for e in bulk)]):
        assert entry.actor is None
        assert entry.actor_email == "gone@example.test"
        assert who_label(entry) == "gone@example.test"


def test_freeze_logs_frozen_at(league):
    stage, entries = make_soccer_stage(entries=2, league=league, rr_legs=1)
    before = snapshot()
    actor = UserFactory()

    generate_round_robin(stage, actor=actor)

    logged = new_entries(before, StageEntry, LogEntry.Action.UPDATE)
    assert {e.object_pk for e in logged} == {str(e.pk) for e in entries}
    for entry in logged:
        old, new = entry.changes_dict["frozen_at"]
        assert old == "None"
        assert new != "None"
        assert entry.additional_data["tournament_id"] == league.tournament_id
        assert entry.actor == actor


def test_auto_seed_logs_entries(host_client, league, host):
    source, _teams = _ranked_source(league, 6)
    target = _target(league, source)
    before = snapshot()
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": target.pk},
    )

    host_client.post(url)

    created = new_entries(before, StageEntry, LogEntry.Action.CREATE)
    assert {e.object_pk for e in created} == {str(e.pk) for e in target.entries.all()}
    assert sorted(e.changes_dict["seed"][1] for e in created) == ["1", "2", "3", "4"]
    assert {e.additional_data["tournament_id"] for e in created} == {league.tournament_id}
    assert {e.actor for e in created} == {host}


def test_catigoal_new_matches_logged():
    actor = UserFactory()
    before = snapshot()

    result = _import(actor, "RCJE26")

    created = new_entries(before, Match, LogEntry.Action.CREATE)
    assert created.count() == result.created["matches"] == Match.objects.count()
    assert {e.object_pk for e in created} == {str(m.pk) for m in Match.objects.all()}
    tournament_id = Match.objects.first().stage.league.tournament_id
    assert {e.additional_data["tournament_id"] for e in created} == {tournament_id}
    assert {e.actor for e in created} == {actor}


def test_catigoal_external_ref_only_change_is_logged():
    actor = UserFactory()
    _import(actor, "RCJE26")
    match = Match.objects.get(sequence=1, stage__league__tournament__slug="rcje26")
    before = snapshot()

    # Republished without a fixture change: only ``external_ref`` moves, via ``update()``.
    _import(actor, "RCJE26", feed("RCJE26", edit_matches=_republish(1)))

    (entry,) = new_entries(before, Match, LogEntry.Action.UPDATE).filter(object_pk=str(match.pk))
    assert set(entry.changes_dict) == {"external_ref"}
    old, new = entry.changes_dict["external_ref"]
    assert json.loads(old) == match.external_ref
    assert json.loads(new)["catigoal"]["last_published"] == "2099-01-01T10:00:00"
    assert entry.actor == actor
    assert entry.additional_data["tournament_id"] == match.stage.league.tournament_id


def test_rescue_run_import_logs_create_per_run(host_client, tournament, host):
    stage = _run_stage(tournament)
    teams = [TeamFactory(league=stage.league, name=f"Team{i}") for i in range(2)]
    round_ = RescueRoundFactory(tournament=tournament, name="R1")
    field = RescueFieldFactory(tournament=tournament, name="F1")
    map_ = RescueMapFactory(stage=stage, name="M1")
    before = snapshot()
    url = reverse(
        "rescue:stage_schedule",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    rows = "".join(
        f"{round_.name},{t.name},{map_.name},{field.name},{tournament.start_date}T09:0{i},1\n"
        for i, t in enumerate(teams)
    )
    upload = io.BytesIO(("Round,Team,Map,Field,StartTime,NormalizationGroupId\n" + rows).encode())
    upload.name = "schedule.csv"
    host_client.post(url, {"action": "import_csv", "file": upload})

    host_client.post(url, {"action": "execute"})

    created = new_entries(before, RescueRun, LogEntry.Action.CREATE)
    assert created.count() == 2
    assert {e.object_pk for e in created} == {str(r.pk) for r in stage.rescue_runs.all()}
    assert {e.changes_dict["team"][1] for e in created} == {str(t.pk) for t in teams}
    assert {e.additional_data["tournament_id"] for e in created} == {tournament.pk}
    assert {e.actor for e in created} == {host}


def test_reopen_entry_is_scoped(stage):
    match = MatchFactory(stage=stage)
    actor = UserFactory()
    match.status = Match.Status.COMPLETED
    match.home_goals, match.away_goals = 3, 1
    match.home_points, match.away_points = Match.auto_points_for(3, 1, stage.league.scoring())
    match.reported_by = UserFactory()
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    before = snapshot()

    reopen_match(match=match, actor=actor, submitted_version=match.version)

    (entry,) = new_entries(before, Match)
    assert entry_markers(entry) == {
        "event": "match_reopen",
        "tournament_id": stage.league.tournament_id,
    }


def _match_referee_entries(before, action):
    return new_entries(before, MatchReferee, action)


def test_manual_referee_assignment_logs_create(host_client, stage, tournament, host):
    match = MatchFactory(stage=stage)
    referee = RefereeFactory(tournament=tournament)
    before = snapshot()
    url = reverse(
        "soccer:match_referee_assign",
        kwargs={"slug": tournament.slug, "code": match.code},
    )

    host_client.post(url, {"referee": referee.pk, "role": "main"})

    mr = MatchReferee.objects.get(match=match, referee=referee)
    (entry,) = _match_referee_entries(before, LogEntry.Action.CREATE)
    assert entry.object_pk == str(mr.pk)
    assert entry.changes_dict["role"] == ["None", "main"]
    assert entry.changes_dict["referee"] == ["None", str(referee.pk)]
    assert entry.additional_data["tournament_id"] == tournament.pk
    assert entry.actor == host


def test_autoplace_placement_logs_referee_create(tournament, league, stage):
    open_field(tournament)
    ref = eligible_referee(league)
    pending_match(stage)
    before = snapshot()
    actor = UserFactory()

    scheduling.autoplace_stage(stage, actor=actor)

    mr = MatchReferee.objects.get()
    (entry,) = _match_referee_entries(before, LogEntry.Action.CREATE)
    assert entry.object_pk == str(mr.pk)
    assert entry.changes_dict["referee"] == ["None", str(ref.pk)]
    assert entry.additional_data["tournament_id"] == tournament.pk
    assert entry.actor == actor


def test_catigoal_referee_sync_logs_create_and_role_change():
    actor = UserFactory()
    _import(actor, "RCJI25")
    match = Match.objects.get(sequence=1, stage__league__tournament__slug="rcji25")
    paulo = MatchReferee.objects.get(match=match, referee__first_name="Paulo")
    assert paulo.role == MatchReferee.Role.ASSISTANT
    before = snapshot()
    officials = [
        {"first_name": "Paulo", "last_name": "Torda"},
        {"first_name": "Nora", "last_name": "Newby"},
    ]

    _import(actor, "RCJI25", feed("RCJI25", edit_matches=_republish(1, referees=officials)))

    tournament_id = match.stage.league.tournament_id
    (created,) = _match_referee_entries(before, LogEntry.Action.CREATE)
    nora = MatchReferee.objects.get(match=match, referee__first_name="Nora")
    assert created.object_pk == str(nora.pk)
    assert created.changes_dict["role"] == ["None", "assistant"]
    (updated,) = _match_referee_entries(before, LogEntry.Action.UPDATE)
    assert updated.object_pk == str(paulo.pk)
    assert updated.changes_dict == {"role": ["assistant", "main"]}
    for entry in (created, updated):
        assert entry.additional_data["tournament_id"] == tournament_id
        assert entry.actor == actor


def test_field_delete_logs_the_cleared_match_field(host_client, tournament, stage, host):
    field = open_field(tournament)
    field.leagues.add(stage.league)
    match = scheduled_match(stage, field=field)
    other = MatchFactory(stage=stage)  # not on the field: untouched
    before = snapshot()

    response = host_client.post(
        reverse(
            "tournament:field_delete",
            kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": field.pk},
        )
    )

    assert response.status_code == 302
    (entry,) = new_entries(before, Match, LogEntry.Action.UPDATE)
    assert entry.object_pk == str(match.pk) != str(other.pk)
    assert entry.changes_dict == {"field": [str(field.pk), "None"]}
    assert entry.additional_data["tournament_id"] == tournament.pk
    assert entry.actor == host


def test_m2m_add_logs_the_new_referee_rows(stage, league):
    match = scheduled_match(stage)
    referee = eligible_referee(league)
    before = snapshot()

    match.referees.add(referee, through_defaults={"role": MatchReferee.Role.MAIN})

    row = MatchReferee.objects.get(match=match, referee=referee)
    (entry,) = _match_referee_entries(before, LogEntry.Action.CREATE)
    assert entry.object_pk == str(row.pk)
    assert entry.changes_dict["role"] == ["None", "main"]


def test_tournament_delete_logs_no_cleared_field_noise(host_client, tournament, stage, host):
    field = open_field(tournament)
    field.leagues.add(stage.league)
    match = scheduled_match(stage, field=field)
    robot = RobotFactory(team=match.home_team)
    ModuleFactory(tournament=tournament, robot=robot)
    before = snapshot()

    response = host_client.post(
        reverse("tournament:delete", kwargs={"slug": tournament.slug}),
        {"confirm_slug": tournament.slug},
    )

    assert response.status_code == 302
    updates = LogEntry.objects.exclude(pk__in=before).filter(action=LogEntry.Action.UPDATE)
    assert [(e.content_type.model, e.changes_dict) for e in updates] == []
