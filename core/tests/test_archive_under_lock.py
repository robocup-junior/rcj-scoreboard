"""Writers re-check the archive on the tournament row they lock (#213).

Dispatch's ``archive_lock`` runs before the write takes the tournament lock, so an
archive can commit in between. Each test lets dispatch see a live tournament (by
patching ``core.mixins.archive_lock``, or by calling the service with a stale
in-memory tournament), archives it in the database, then checks the writer refuses
in its usual shape and writes nothing.
"""

import datetime
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.archive import ARCHIVED_MESSAGE, TournamentArchived, lock_tournament
from core.models import Field, League, StageEntry, Tournament
from core.referee_import import COLUMNS
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from rescue.models import RescueField, RescueRound
from soccer.assignments import (
    AssignmentError,
    assign_referee,
    remove_referee,
    update_conflicts,
)
from soccer.fixtures import FixtureGenerationError, generate_fixtures, generate_single_elim
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    FieldAvailability,
    Match,
    MatchReferee,
    Referee,
    RefereeTeamConflict,
)
from soccer.schedule_changes import (
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
    resolve_match,
)
from soccer.scheduling import autoplace_stage
from soccer.services import AutoSeedError, auto_seed_from_source
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
)
from soccer.tests.scheduling_helpers import at, open_field, pending_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _archive(tournament):
    with unlogged_writes("test data: another request archives the tournament"):
        Tournament.objects.filter(pk=tournament.pk).update(
            is_archived=True, archived_at=timezone.now()
        )


@pytest.fixture
def archive_after_dispatch(monkeypatch, tournament):
    """Dispatch's archive check saw a live tournament; the archive commits right after."""
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(tournament)


def _assert_locked_page(response):
    assert response.status_code == 423
    assert b"Changes are locked" in response.content


def test_lock_tournament_returns_the_live_row_and_refuses_an_archived_one(tournament):
    assert lock_tournament(tournament.pk) == tournament
    _archive(tournament)
    with pytest.raises(TournamentArchived) as exc:
        lock_tournament(tournament.pk)
    assert exc.value.tournament.is_archived


# -- HTML views: the "Changes are locked" page ------------------------------------------


def _field_url(name, league, field=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    if field is not None:
        kwargs["pk"] = field.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _field_data(league, name="Field 01", short_name="F1"):
    """A complete field form POST: since #377 the form also sets the field's leagues."""
    return {"name": name, "short_name": short_name, "scope": "listed", "leagues": [league.pk]}


def test_field_create_refuses_an_archive_after_dispatch(
    host_client, league, archive_after_dispatch
):
    response = host_client.post(_field_url("field_create", league), _field_data(league))
    _assert_locked_page(response)
    assert not Field.objects.exists()


def test_field_create_still_writes_when_live(host_client, league, monkeypatch):
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    response = host_client.post(_field_url("field_create", league), _field_data(league))
    assert response.status_code == 302
    assert Field.objects.filter(name="Field 01").exists()


def test_field_delete_refuses_an_archive_after_dispatch(host_client, league, monkeypatch):
    field = FieldFactory(tournament=league.tournament, name="Main Pitch")
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(league.tournament)
    _assert_locked_page(host_client.post(_field_url("field_delete", league, field)))
    assert Field.objects.filter(pk=field.pk).exists()


def test_league_create_refuses_an_archive_after_dispatch(
    host_client, tournament, archive_after_dispatch
):
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    data = {
        "name": "Late League",
        "abbrev": "LTE",
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }
    _assert_locked_page(host_client.post(url, data))
    assert not tournament.leagues.filter(abbrev="LTE").exists()


def test_league_reorder_answers_json_callers_in_their_shape(host_client, tournament, monkeypatch):
    leagues = [LeagueFactory(tournament=tournament, abbrev=f"O{n}", order=n) for n in (1, 2, 3)]
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(tournament)
    url = reverse("tournament:league_reorder", kwargs={"slug": tournament.slug})
    body = json.dumps({"ordered_ids": [lg.pk for lg in reversed(leagues)]})
    response = host_client.post(url, data=body, content_type="application/json")
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}
    assert [League.objects.get(pk=lg.pk).order for lg in leagues] == [1, 2, 3]


def test_field_edit_refuses_an_archive_after_dispatch(host_client, league, monkeypatch):
    field = FieldFactory(tournament=league.tournament, name="Main Pitch")
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(league.tournament)
    url = _field_url("field_edit", league, field)
    _assert_locked_page(host_client.post(url, _field_data(league, name="Renamed", short_name="RN")))
    field.refresh_from_db()
    assert field.name == "Main Pitch"


def _window_url(name, league, field, window=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": field.pk}
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


@pytest.mark.parametrize("action", ["create", "edit", "delete"])
def test_availability_writes_refuse_an_archive_after_dispatch(
    host_client, league, monkeypatch, action
):
    field = FieldFactory(tournament=league.tournament)
    window = FieldAvailabilityFactory(field=field)
    before = list(FieldAvailability.objects.values_list("pk", "date", "starts_at", "ends_at"))
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(league.tournament)
    data = {"date": window.date.isoformat(), "starts_at": "07:00", "ends_at": "08:00"}
    url = {
        "create": _window_url("availability_create", league, field),
        "edit": _window_url("availability_edit", league, field, window),
        "delete": _window_url("availability_delete", league, field, window),
    }[action]
    _assert_locked_page(host_client.post(url, {} if action == "delete" else data))
    assert list(FieldAvailability.objects.values_list("pk", "date", "starts_at", "ends_at")) == (
        before
    )


def test_tournament_edit_does_not_unarchive_an_archive_after_dispatch(
    host_client, tournament, monkeypatch
):
    # The view loaded the live tournament; the archive commits during dispatch's check.
    def archive_late(view, request, loaded, back_url=None):
        _archive(loaded)

    monkeypatch.setattr("core.mixins.archive_lock", archive_late)
    url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    payload = {
        "name": "Renamed",
        "slug": tournament.slug,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "description": tournament.description,
    }
    _assert_locked_page(host_client.post(url, payload))
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert tournament.name != "Renamed"


def test_tournament_delete_refuses_an_archive_after_dispatch(
    host_client, tournament, archive_after_dispatch
):
    url = reverse("tournament:delete", kwargs={"slug": tournament.slug})
    _assert_locked_page(host_client.post(url, {"confirm_slug": tournament.slug}))
    assert Tournament.objects.filter(pk=tournament.pk).exists()


def test_referee_import_confirm_refuses_an_archive_after_dispatch(
    host_client, tournament, league, monkeypatch
):
    upload = reverse("tournament:referee_import", kwargs={"slug": tournament.slug})
    row = {"first_name": "Tim", "last_name": "Roth", "eligible_leagues": "IR"}
    body = (",".join(COLUMNS) + "\n" + ",".join(row.get(c, "") for c in COLUMNS) + "\n").encode()
    response = host_client.post(upload, {"file": SimpleUploadedFile("refs.csv", body)})
    assert response.status_code == 200
    stash = host_client.session[f"referee_import:{tournament.pk}"]
    assert stash["summary"]["create"] == 1

    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(tournament)
    response = host_client.post(
        reverse("tournament:referee_import_confirm", kwargs={"slug": tournament.slug}),
        {"preview_id": stash["preview_id"]},
    )
    _assert_locked_page(response)
    assert not Referee.objects.exists()


@pytest.mark.parametrize(("plural", "model"), [("rounds", RescueRound), ("fields", RescueField)])
def test_rescue_bulk_add_refuses_an_archive_after_dispatch(
    host_client, tournament, plural, model, archive_after_dispatch
):
    before = model.objects.filter(tournament=tournament).count()
    response = host_client.post(
        reverse(f"rescue:{plural}", kwargs={"slug": tournament.slug}),
        {"action": "bulk", "prefix": "R", "count": 3},
    )
    _assert_locked_page(response)
    assert model.objects.filter(tournament=tournament).count() == before


@pytest.mark.parametrize(("plural", "model"), [("rounds", RescueRound), ("fields", RescueField)])
def test_rescue_single_add_refuses_an_archive_after_dispatch(
    host_client, tournament, plural, model, archive_after_dispatch
):
    before = model.objects.filter(tournament=tournament).count()
    response = host_client.post(
        reverse(f"rescue:{plural}", kwargs={"slug": tournament.slug}), {"name": "Late 1"}
    )
    _assert_locked_page(response)
    assert model.objects.filter(tournament=tournament).count() == before


def test_bulk_add_answers_json_callers_in_their_shape(
    host_client, tournament, archive_after_dispatch
):
    response = host_client.post(
        reverse("rescue:rounds", kwargs={"slug": tournament.slug}),
        {"action": "bulk", "prefix": "R", "count": 3},
        headers={"accept": "application/json"},
    )
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}


# -- Schedule changes: ScheduleChangeError, shown on the schedule form ------------------


def _match_schedule_url(match):
    return reverse(
        "soccer:match_schedule",
        kwargs={"slug": match.stage.league.tournament.slug, "code": match.code},
    )


def test_schedule_view_refuses_an_archive_after_dispatch(
    host_client, stage, archive_after_dispatch
):
    tournament = stage.league.tournament
    match = pending_match(stage)
    field = FieldFactory(tournament=tournament)
    response = host_client.post(
        _match_schedule_url(match),
        {
            "version": match.version,
            "scheduled_start": at(tournament, 10).strftime("%Y-%m-%dT%H:%M"),
            "field": field.pk,
        },
    )
    assert response.status_code == 400
    assert ARCHIVED_MESSAGE in response.content.decode()
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == (None, None, 0)


def test_change_schedule_refuses_an_archive_after_the_check(stage):
    tournament = stage.league.tournament
    match = pending_match(stage)
    field = FieldFactory(tournament=tournament)
    _archive(tournament)  # ``match`` still carries the live tournament the view saw
    with pytest.raises(ScheduleChangeError, match="archived"):
        change_schedule([ScheduleChange(match, 0, at(tournament, 10), field)])
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == (None, None, 0)


def test_resolve_match_refuses_an_archive_after_the_check(stage):
    tournament = stage.league.tournament
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    open_field(tournament)
    match = pending_match(stage)
    _archive(tournament)
    with pytest.raises(ScheduleChangeError, match="archived"):
        resolve_match(match, version=0)
    match.refresh_from_db()
    assert (match.scheduled_start, match.version) == (None, 0)


def test_autoplace_refuses_an_archive_after_the_check(stage):
    tournament = stage.league.tournament
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    open_field(tournament)
    match = pending_match(stage)
    _archive(tournament)
    # ValueError is the refusal autoplace's views already render.
    with pytest.raises(ValueError, match="archived"):
        autoplace_stage(stage)
    match.refresh_from_db()
    assert match.scheduled_start is None


@pytest.mark.parametrize("stage_type", [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS])
def test_round_robin_and_swiss_generation_refuse_an_archive_after_the_check(stage_type):
    stage, _ = make_soccer_stage(stage_type, entries=4)
    _archive(stage.league.tournament)
    with pytest.raises(FixtureGenerationError, match="archived"):
        generate_fixtures(stage)
    assert not Match.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


def test_auto_seed_refuses_an_archive_after_the_check(stage):
    entries = list(StageEntry.objects.filter(stage=stage).values_list("pk", flat=True))
    _archive(stage.league.tournament)
    # AutoSeedError is what the seeding and advance views already render.
    with pytest.raises(AutoSeedError, match="archived"):
        auto_seed_from_source(stage)
    assert list(StageEntry.objects.filter(stage=stage).values_list("pk", flat=True)) == entries


def test_single_elim_generation_refuses_an_archive_after_the_check():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=4)
    _archive(stage.league.tournament)
    # FixtureGenerationError is the refusal the fixture and advance views already render.
    with pytest.raises(FixtureGenerationError, match="archived"):
        generate_single_elim(stage)
    assert not Match.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


# -- Referee assignments: AssignmentError, flashed on the match edit page ---------------


@pytest.fixture
def scheduled(stage):
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    return MatchFactory(stage=stage, scheduled_start=start)


def _referee_url(name, match, **extra):
    kwargs = {"slug": match.stage.league.tournament.slug, "code": match.code, **extra}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def test_referee_assign_view_refuses_an_archive_after_dispatch(
    host_client, tournament, scheduled, archive_after_dispatch
):
    referee = RefereeFactory(tournament=tournament)
    response = host_client.post(
        _referee_url("match_referee_assign", scheduled),
        {"referee": referee.pk, "role": "main"},
        follow=True,
    )
    assert ARCHIVED_MESSAGE in [m.message for m in response.context["messages"]]
    assert not MatchReferee.objects.exists()
    assert Match.objects.get(pk=scheduled.pk).version == scheduled.version


def test_assign_and_remove_refuse_an_archive_after_the_check(tournament, scheduled):
    referee = RefereeFactory(tournament=tournament)
    assigned = MatchRefereeFactory(match=scheduled, referee=RefereeFactory(tournament=tournament))
    _archive(tournament)
    with pytest.raises(AssignmentError, match="archived"):
        assign_referee(scheduled, referee)
    with pytest.raises(AssignmentError, match="archived"):
        remove_referee(scheduled, assigned.pk)
    assert list(MatchReferee.objects.values_list("pk", flat=True)) == [assigned.pk]


# Referee and conflict writes (#382) take the same lock as assign and remove.


def _tournament_url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def test_referee_edit_refuses_an_archive_after_dispatch(
    host_client, tournament, archive_after_dispatch
):
    referee = RefereeFactory(tournament=tournament, first_name="Ada", last_name="Lovelace")
    url = _tournament_url("referee_edit", tournament, pk=referee.pk)
    data = {"first_name": "Renamed", "last_name": "Lovelace", "active": "on"}
    _assert_locked_page(host_client.post(url, data))
    assert Referee.objects.get(pk=referee.pk).first_name == "Ada"


def test_conflict_add_and_remove_refuse_an_archive_after_dispatch(
    host_client, tournament, archive_after_dispatch
):
    referee = RefereeFactory(tournament=tournament)
    league = LeagueFactory(tournament=tournament)
    kept = RefereeTeamConflictFactory(referee=referee, team=TeamFactory(league=league))
    other = TeamFactory(league=league)
    add_url = _tournament_url("referee_conflict_create", tournament, pk=referee.pk)
    _assert_locked_page(host_client.post(add_url, {"teams": [other.pk]}))
    delete_url = _tournament_url("referee_conflict_delete", tournament, pk=referee.pk, cid=kept.pk)
    _assert_locked_page(host_client.post(delete_url))
    assert list(RefereeTeamConflict.objects.values_list("pk", flat=True)) == [kept.pk]


def test_update_conflicts_refuses_an_archive_after_the_check(tournament):
    referee = RefereeFactory(tournament=tournament)
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    _archive(tournament)
    with pytest.raises(TournamentArchived):
        update_conflicts(referee, add=[team.pk])
    assert not RefereeTeamConflict.objects.exists()


# -- the tournament-level Fields page (#377) ----------------------------------------------


def _all_url(name, tournament, field=None, window=None):
    kwargs = {"slug": tournament.slug}
    if field is not None:
        kwargs["pk"] = field.pk
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def test_tournament_field_create_refuses_an_archive_after_dispatch(
    host_client, tournament, archive_after_dispatch
):
    data = {"name": "Table 1", "short_name": "T1", "table_type": "1v1", "scope": "any"}
    _assert_locked_page(host_client.post(_all_url("field_create_all", tournament), data))
    assert not Field.objects.exists()


@pytest.mark.parametrize("action", ["edit", "delete"])
def test_tournament_field_edit_and_delete_refuse_an_archive_after_dispatch(
    host_client, tournament, monkeypatch, action
):
    field = FieldFactory(tournament=tournament, name="Main Pitch 1", table_type="other")
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(tournament)
    data = {"name": "Renamed 1", "short_name": "R1", "table_type": "2v2", "scope": "any"}
    _assert_locked_page(host_client.post(_all_url(f"field_{action}_all", tournament, field), data))
    field.refresh_from_db()
    assert (field.name, field.table_type) == ("Main Pitch 1", "other")


def test_tournament_window_create_refuses_an_archive_after_dispatch(
    host_client, tournament, archive_after_dispatch
):
    field = FieldFactory(tournament=tournament)
    data = {"date": tournament.start_date.isoformat(), "starts_at": "07:00", "ends_at": "08:00"}
    _assert_locked_page(
        host_client.post(_all_url("field_availability_create_all", tournament, field), data)
    )
    assert not FieldAvailability.objects.exists()
