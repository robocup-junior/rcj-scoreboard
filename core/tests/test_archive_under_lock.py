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
from core.csv_import_volunteer import COLUMN_ORDER as VOLUNTEER_COLUMNS
from core.forms.tournament import blank_if_none
from core.models import Field, League, Stage, StageEntry, Tournament, Volunteer
from core.referee_import import COLUMNS
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
    VolunteerFactory,
)
from core.tests.volunteer_import_helpers import post_confirm
from rescue import views as rescue_views
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.models import RescueField, RescueRound, RescueRun
from rescue.portal import get_or_create_team_profile
from rescue.reservations import RescueReservationBooking, ReservationError, book_slot
from rescue.run_writes import run_version
from rescue.tests.factories import (
    RescueMapFactory,
    RescueReservationFactory,
    RescueReservationSlotFactory,
    RescueRunFactory,
)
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
    MatchCapabilityToken,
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
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
    report_match,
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


# -- Remaining write paths (the sweep after #401) ----------------------------------------
#
# Each test lets dispatch see a live tournament, then (when ``archived``) commits the
# archive before the write takes its tournament lock. Archived: the usual refusal and
# nothing written. Live: the same request still writes.


@pytest.fixture
def dispatch_sees_live(monkeypatch):
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)


def _settle(tournament, archived):
    if archived:
        _archive(tournament)


both = pytest.mark.parametrize("archived", [True, False], ids=["archived", "live"])


# Stage entries: ``_lock_stage_for_write`` takes the tournament lock before the stage.


def _stage_url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"tournament:{name}", kwargs={**kwargs, **extra})


def _entries(stage):
    return sorted(stage.entries.values_list("pk", "team_id", "status", "group", "seed"))


@both
@pytest.mark.parametrize(
    "action",
    ["withdraw", "activate", "create", "delete", "reset_to_source", "bulk_update"],
)
def test_stage_entry_writes_recheck_the_archive_under_the_lock(
    host_client, stage, dispatch_sees_live, action, archived
):
    entry = StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    spare = TeamFactory(league=stage.league)
    if action == "activate":
        with unlogged_writes("test data: a withdrawn entry"):
            StageEntry.objects.filter(pk=entry.pk).update(status=StageEntry.Status.WITHDRAWN)
    before = _entries(stage)
    url, data = {
        "withdraw": (_stage_url("entry_withdraw", stage, eid=entry.pk), {}),
        "activate": (_stage_url("entry_activate", stage, eid=entry.pk), {}),
        "create": (_stage_url("entry_create", stage), {"team": spare.pk}),
        "delete": (_stage_url("entry_delete", stage, eid=entry.pk), {}),
        "reset_to_source": (_stage_url("entry_populate_from_source", stage), {}),
        # The Fixtures page's inline group and seed save (#416).
        "bulk_update": (
            _stage_url("entry_bulk_update", stage),
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(entry.pk),
                "form-0-group": "2",
                "form-0-seed": "2",
                "form-0-orig_group": blank_if_none(entry.group),
                "form-0-orig_seed": blank_if_none(entry.seed),
            },
        ),
    }[action]
    _settle(stage.league.tournament, archived)
    response = host_client.post(url, data)
    if archived:
        _assert_locked_page(response)
        assert _entries(stage) == before
    else:
        assert response.status_code == 302
        assert _entries(stage) != before


@both
def test_stage_unfreeze_rechecks_the_archive_under_the_lock(
    host_client, stage, dispatch_sees_live, archived
):
    entry = StageEntryFactory(stage=stage)
    with unlogged_writes("test data: a frozen entry"):
        StageEntry.objects.filter(pk=entry.pk).update(frozen_at=timezone.now())
    match = MatchFactory(stage=stage)
    _settle(stage.league.tournament, archived)
    response = host_client.post(_stage_url("stage_unfreeze", stage))
    entry.refresh_from_db()
    if archived:
        _assert_locked_page(response)
        assert entry.frozen_at is not None
        assert Match.objects.filter(pk=match.pk).exists()
    else:
        assert response.status_code == 302
        assert entry.frozen_at is None
        assert not Match.objects.filter(pk=match.pk).exists()


# Result writes: ``commit_match_result_cas`` takes the tournament lock first.


def _soccer_url(name, match):
    kwargs = {"slug": match.stage.league.tournament.slug, "code": match.code}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def _result(match):
    match.refresh_from_db()
    return (match.status, match.home_goals, match.away_goals, match.version)


@both
def test_match_edit_result_rechecks_the_archive_under_the_lock(
    host_client, stage, dispatch_sees_live, archived
):
    match = MatchFactory(stage=stage)
    before = _result(match)
    _settle(stage.league.tournament, archived)
    data = {
        "version": match.version,
        "status": "completed",
        "home_goals": "2",
        "away_goals": "1",
        "forfeit_side": "",
        "comment": "",
    }
    response = host_client.post(_soccer_url("match_edit", match), data)
    if archived:
        _assert_locked_page(response)
        assert _result(match) == before
    else:
        assert response.status_code == 302
        assert _result(match)[:3] == (Match.Status.COMPLETED, 2, 1)


def test_a_result_saved_just_before_an_archive_says_the_bracket_was_not_updated(
    host_client, stage, dispatch_sees_live, monkeypatch
):
    match = MatchFactory(stage=stage)

    def archived_before_propagation(*args, **kwargs):
        _archive(stage.league.tournament)
        return False

    monkeypatch.setattr(
        "soccer.views.match_edit.resolve_downstream_placeholders_best_effort",
        archived_before_propagation,
    )
    data = {
        "version": match.version,
        "status": "completed",
        "home_goals": "2",
        "away_goals": "1",
        "forfeit_side": "",
        "comment": "",
    }
    response = host_client.post(_soccer_url("match_edit", match), data, follow=True)
    text = response.content.decode()
    assert "was archived just now" in text and "Please contact the host" not in text
    assert _result(match)[:3] == (Match.Status.COMPLETED, 2, 1)


@both
def test_results_grid_rechecks_the_archive_under_the_lock(
    host_client, stage, dispatch_sees_live, archived
):
    match = MatchFactory(stage=stage)
    before = _result(match)
    _settle(stage.league.tournament, archived)
    body = {"home_goals": 2, "away_goals": 1, "version": match.version}
    response = host_client.post(
        _soccer_url("match_result_json", match),
        data=json.dumps(body),
        content_type="application/json",
    )
    if archived:
        assert response.status_code == 423
        assert response.json() == {"ok": False, "reason": "archived"}
        assert _result(match) == before
    else:
        assert response.status_code == 200
        assert _result(match)[:3] == (Match.Status.COMPLETED, 2, 1)


@both
def test_match_reopen_rechecks_the_archive_under_the_lock(
    host_client, stage, dispatch_sees_live, archived
):
    match = report_match(MatchFactory(stage=stage), 3, 1)
    before = _result(match)
    _settle(stage.league.tournament, archived)
    response = host_client.post(_soccer_url("match_reopen", match), {"version": match.version})
    if archived:
        _assert_locked_page(response)
        assert _result(match) == before
    else:
        assert response.status_code == 302
        assert _result(match)[0] == Match.Status.SCHEDULED


def _final_and_semi():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=4)
    bracket = {m.code.rsplit(":", 1)[1]: m for m in generate_single_elim(stage)}
    return bracket["F"], report_match(bracket["SF1"], 3, 1)


@both
def test_result_propagation_rechecks_the_archive_under_the_lock(archived):
    final, sf1 = _final_and_semi()
    _settle(final.stage.league.tournament, archived)
    propagated = resolve_downstream_placeholders_best_effort(
        sf1, actor=None, expected_feeder_version=sf1.version
    )
    final.refresh_from_db()
    # False tells the caller to warn: the archived bracket keeps its placeholder.
    assert propagated is (not archived)
    assert (final.home_team_id is None) is archived


def test_referee_app_link_mint_refuses_an_archive_after_dispatch(
    host_client, stage, dispatch_sees_live
):
    match = MatchFactory(stage=stage)
    _archive(stage.league.tournament)
    _assert_locked_page(host_client.post(_soccer_url("match_referee_app", match)))
    assert not MatchCapabilityToken.objects.exists()


def test_referee_app_link_revoke_refuses_an_archive_after_dispatch(
    host_client, stage, dispatch_sees_live
):
    match = MatchFactory(stage=stage)
    token, _raw = MatchCapabilityToken.mint(
        match=match, created_by=UserFactory(), ttl=datetime.timedelta(hours=3)
    )
    _archive(stage.league.tournament)
    _assert_locked_page(host_client.post(_soccer_url("match_referee_app_revoke", match)))
    token.refresh_from_db()
    assert token.revoked_at is None


def test_autoplace_view_answers_an_archive_after_dispatch_with_423(
    host_client, stage, dispatch_sees_live
):
    # It used to reach ``TournamentArchived`` unhandled in its pre-run check: a 500.
    match = pending_match(stage)
    _archive(stage.league.tournament)
    _assert_locked_page(host_client.post(_stage_url("stage_autoplace_confirm", stage)))
    match.refresh_from_db()
    assert match.scheduled_start is None


# Stage create, next stage and reorder: the ordering mixins lock the tournament first.


@both
def test_stage_create_rechecks_the_archive_under_the_lock(
    host_client, league, dispatch_sees_live, archived
):
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    _settle(league.tournament, archived)
    response = host_client.post(
        url, {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 1}
    )
    if archived:
        _assert_locked_page(response)
        assert not league.stages.exists()
    else:
        assert response.status_code == 302
        assert league.stages.filter(name="Groups").exists()


def test_stage_create_next_refuses_an_archive_after_dispatch(
    host_client, stage, dispatch_sees_live
):
    _archive(stage.league.tournament)
    response = host_client.post(
        _stage_url("stage_create_next", stage),
        {"name": "Finals", "stage_type": STAGE_TYPE_SINGLE_ELIM, "se_bracket_size": 4},
    )
    _assert_locked_page(response)
    assert list(stage.league.stages.all()) == [stage]


@both
def test_stage_reorder_rechecks_the_archive_under_the_lock(
    host_client, league, dispatch_sees_live, archived
):
    stages = [StageFactory(league=league, order=n) for n in (1, 2)]
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    _settle(league.tournament, archived)
    body = json.dumps({"ordered_ids": [s.pk for s in reversed(stages)]})
    response = host_client.post(url, data=body, content_type="application/json")
    orders = [Stage.objects.get(pk=s.pk).order for s in stages]
    if archived:
        assert response.status_code == 423
        assert response.json() == {"ok": False, "reason": "archived"}
        assert orders == [1, 2]
    else:
        assert response.status_code == 204
        assert orders == [2, 1]


# Deletes through ``ConfirmDeleteView``: the tournament lock comes before the row lock.


def _delete_target(name, league):
    tournament = league.tournament
    if name == "stage_delete":
        stage = StageFactory(league=league)
        return stage, _stage_url(name, stage), {}
    if name == "league_delete":
        url = reverse(
            f"tournament:{name}", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
        )
        return league, url, {"confirm_abbrev": league.abbrev}
    if name == "team_delete":
        team = TeamFactory(league=league)
        kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, "pk": team.pk}
        return team, reverse(f"tournament:{name}", kwargs=kwargs), {}
    if name == "referee_delete":
        referee = RefereeFactory(tournament=tournament)
        return referee, _tournament_url(name, tournament, pk=referee.pk), {}
    volunteer = VolunteerFactory(tournament=tournament)
    return volunteer, _tournament_url(name, tournament, pk=volunteer.pk), {}


@both
@pytest.mark.parametrize(
    "name", ["stage_delete", "league_delete", "team_delete", "referee_delete", "volunteer_delete"]
)
def test_deletes_recheck_the_archive_under_the_lock(
    host_client, league, dispatch_sees_live, name, archived
):
    obj, url, data = _delete_target(name, league)
    _settle(league.tournament, archived)
    response = host_client.post(url, data)
    exists = type(obj).objects.filter(pk=obj.pk).exists()
    if archived:
        _assert_locked_page(response)
        assert exists
    else:
        assert response.status_code == 302
        assert not exists


# CSV import confirms: the tournament lock comes before the league / volunteer rows.


@both
def test_team_import_confirm_rechecks_the_archive_under_the_lock(
    host_client, league, dispatch_sees_live, archived
):
    upload = reverse(
        "tournament:team_import", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    body = b"name,country,seed,start_number,mentor_name,mentor_email,members\nLate,SK,,,,,\n"
    csv_file = SimpleUploadedFile("teams.csv", body, content_type="text/csv")
    assert host_client.post(upload, {"csv_file": csv_file}).status_code == 200
    _settle(league.tournament, archived)
    response = host_client.post(f"{upload}confirm/")
    if archived:
        _assert_locked_page(response)
        assert not league.teams.exists()
    else:
        assert response.status_code == 302
        assert league.teams.filter(name="Late").exists()


@both
def test_volunteer_import_confirm_rechecks_the_archive_under_the_lock(
    host_client, tournament, dispatch_sees_live, archived
):
    names = {"first_name": "Ada", "last_name": "Late"}
    header = ",".join(VOLUNTEER_COLUMNS)
    row = ",".join(names.get(column, "") for column in VOLUNTEER_COLUMNS)
    csv_file = SimpleUploadedFile("volunteers.csv", f"{header}\n{row}\n".encode())
    upload = _tournament_url("volunteer_import", tournament)
    assert host_client.post(upload, {"csv_file": csv_file}).status_code == 200
    _settle(tournament, archived)
    response = post_confirm(host_client, tournament)
    if archived:
        _assert_locked_page(response)
        assert not Volunteer.objects.exists()
    else:
        assert response.status_code == 302
        assert Volunteer.objects.filter(last_name="Late").exists()


# Rescue writers that lock a run, map, league or profile row take the tournament lock first.


def _rescue_stage(tournament, stage_type=RESCUE_STAGE_TYPE_LINE):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE, abbrev="RSC")
    return StageFactory(league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type)


def _rescue_url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"rescue:{name}", kwargs={**kwargs, **extra})


@both
def test_rescue_stage_create_rechecks_the_archive_under_the_lock(
    host_client, tournament, dispatch_sees_live, archived
):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE, abbrev="RSC")
    url = reverse("rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": "RSC"})
    _settle(tournament, archived)
    response = host_client.post(url, {"name": "Line run", "stage_type": RESCUE_STAGE_TYPE_LINE})
    if archived:
        _assert_locked_page(response)
        assert not league.stages.exists()
    else:
        assert response.status_code == 302
        assert league.stages.filter(name="Line run").exists()


@both
def test_rescue_run_edit_rechecks_the_archive_under_the_lock(
    host_client, tournament, dispatch_sees_live, archived
):
    stage = _rescue_stage(tournament)
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=42)
    _settle(tournament, archived)
    response = host_client.post(
        _rescue_url("stage_run_edit", stage, run_pk=run.pk),
        {"action": "reset", "version": run_version(run)},
    )
    run.refresh_from_db()
    if archived:
        _assert_locked_page(response)
        assert (run.status, run.score) == (RescueRun.Status.SCORED, 42)
    else:
        assert response.status_code == 302
        assert (run.status, run.score) == (RescueRun.Status.PENDING, 0)


def test_rescue_judge_refuses_an_archive_after_dispatch(
    host_client, tournament, dispatch_sees_live
):
    stage = _rescue_stage(tournament, RESCUE_STAGE_TYPE_SIMULATION)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.READY)
    _archive(tournament)
    response = host_client.post(
        _rescue_url("stage_run_judge_simulation", stage, run_pk=run.pk), {"score": 10}
    )
    _assert_locked_page(response)
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.READY, 0)


@pytest.mark.parametrize("name", ["stage_map_editor", "stage_map_import"])
def test_rescue_map_writes_refuse_an_archive_after_dispatch(
    host_client, tournament, dispatch_sees_live, name
):
    stage = _rescue_stage(tournament)
    map_ = RescueMapFactory(stage=stage, name="Original")
    _archive(tournament)
    response = host_client.post(_rescue_url(name, stage, map_pk=map_.pk), {"name": "Renamed"})
    _assert_locked_page(response)
    map_.refresh_from_db()
    assert map_.name == "Original"


def test_rescue_schedule_save_refuses_an_archive_after_dispatch(
    host_client, tournament, dispatch_sees_live
):
    stage = _rescue_stage(tournament)
    session = host_client.session
    session[f"{rescue_views._SESSION_PREVIEW_KEY}:{stage.pk}"] = [{"team": "Late"}]
    session.save()
    _archive(tournament)
    response = host_client.post(_rescue_url("stage_schedule", stage), {"action": "execute"})
    _assert_locked_page(response)
    assert not RescueRun.objects.filter(stage=stage).exists()


@both
def test_rescue_portal_link_regenerate_rechecks_the_archive_under_the_lock(
    host_client, tournament, dispatch_sees_live, archived
):
    team = TeamFactory(league=_rescue_stage(tournament).league)
    profile = get_or_create_team_profile(team)
    before = profile.access_token
    url = reverse(
        "rescue:team_portal_regenerate", kwargs={"slug": tournament.slug, "team_pk": team.pk}
    )
    _settle(tournament, archived)
    response = host_client.post(url)
    profile.refresh_from_db()
    if archived:
        _assert_locked_page(response)
        assert profile.access_token == before
    else:
        assert response.status_code == 302
        assert profile.access_token != before


@both
def test_rescue_slot_booking_rechecks_the_archive_under_the_lock(archived):
    reservation = RescueReservationFactory()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    team = TeamFactory(
        league=LeagueFactory(tournament=reservation.tournament, league_type=League.Type.RESCUE)
    )
    _settle(reservation.tournament, archived)
    if archived:
        # ReservationError is the refusal the portal's booking page already shows.
        with pytest.raises(ReservationError, match="archived"):
            book_slot(slot, team)
        assert not RescueReservationBooking.objects.exists()
    else:
        assert book_slot(slot, team).slot_id == slot.pk
