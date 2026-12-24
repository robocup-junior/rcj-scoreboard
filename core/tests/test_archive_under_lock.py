"""Writers re-check the archive on the tournament row they lock (#213).

Dispatch's ``archive_lock`` runs before the write takes the tournament lock, so an
archive can commit in between. Each writer lets dispatch see a live tournament (by
patching ``core.mixins.archive_lock``, or by calling the service with a stale
in-memory tournament), archives it in the database, then checks it refuses in its
usual shape and writes nothing.

Most writers are rows of one table (``WRITERS``): a generator that sets up, yields the
tournament to archive, then makes the request and asserts the refusal and unchanged
state. ``_exercise`` runs every row and reports each failure under the writer's name.
"""

import datetime
import json
from dataclasses import dataclass
from functools import partial

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.archive import ARCHIVED_MESSAGE, TournamentArchived, lock_tournament
from core.models import Field, League, Person, Stage, StageEntry, Tournament
from core.people.csv_import import COLUMN_ORDER as VOLUNTEER_COLUMNS
from core.referees.csv_import import COLUMNS
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    PersonFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.person_page_helpers import person_page_data
from core.tests.team_import_views_helpers import _confirm_preview
from core.tests.volunteer_import_helpers import post_confirm
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.models import RescueRun
from rescue.run_writes import run_version
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from soccer.fixtures import FixtureGenerationError, generate_fixtures, generate_single_elim
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    MatchCapabilityToken,
    MatchReferee,
    Referee,
    RefereeTeamConflict,
)
from soccer.referees.assignments import (
    AssignmentError,
    assign_referee,
    remove_referee,
    update_conflicts,
)
from soccer.schedule.autoplace import autoplace_stage
from soccer.schedule.changes import (
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
    resolve_match,
)
from soccer.services import AutoSeedError, auto_seed_from_source
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.tests.calendar_moves_helpers import resolve, set_importance
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    make_soccer_stage,
    report_match,
)
from soccer.tests.scheduling_helpers import at, open_field, pending_match
from tests.audit_guard import unlogged_writes
from tests.helpers import stage_entry_tokens

pytestmark = pytest.mark.django_db


def _archive(tournament):
    with unlogged_writes("test data: another request archives the tournament"):
        Tournament.objects.filter(pk=tournament.pk).update(
            is_archived=True, archived_at=timezone.now()
        )


@pytest.fixture
def dispatch_sees_live(monkeypatch):
    """Dispatch's archive check saw a live tournament; the archive commits right after."""
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)


def _assert_locked_page(response):
    assert response.status_code == 423
    assert b"Changes are locked" in response.content


def _assert_locked_json(response):
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}


def _pks(manager):
    return sorted(manager.values_list("pk", flat=True))


@pytest.mark.sweep
def test_lock_tournament_returns_the_live_row_and_refuses_an_archived_one(tournament):
    assert lock_tournament(tournament.pk) == tournament
    _archive(tournament)
    with pytest.raises(TournamentArchived) as exc:
        lock_tournament(tournament.pk)
    assert exc.value.tournament.is_archived


# -- The table of writers ---------------------------------------------------------------


@dataclass
class World:
    """The tournament every view writer runs in, and whether it gets archived."""

    client: Client
    stage: Stage
    archived: bool

    @property
    def league(self):
        return self.stage.league

    @property
    def tournament(self):
        return self.stage.league.tournament


WRITERS = {}


def writer(fn):
    """Register a one-writer generator under its name."""
    WRITERS[fn.__name__] = fn
    return fn


def writers(*names):
    """Register one generator for several writers; it receives the writer's ``name``."""

    def register(fn):
        WRITERS.update({name: partial(fn, name=name) for name in names})
        return fn

    return register


def _exercise(table, world):
    """Set every writer up, archive what they name (when ``world.archived``), then let each
    make its request and check it. Returns one line per failing writer, naming it."""
    runs = {name: make(world) for name, make in table.items()}
    tournaments = [next(run) for run in runs.values()]  # every setup runs while all are live
    for tournament in tournaments if world.archived else ():
        _archive(tournament)
    failures = []
    for name, run in runs.items():
        try:
            next(run, None)
        except (Exception, pytest.fail.Exception) as exc:  # raises() failures are not Exceptions
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
    return failures


# The default run keeps one writer per kind of refusal (a page, a JSON answer, a service error, a
# rescue writer, an import confirm, a delete); the sweep runs every writer in the table.
REPRESENTATIVE_WRITERS = (
    "stage_delete",
    "volunteer_import_confirm",
    "rescue_run_edit",
    "result_propagation",
    "results_grid",
    "service_auto_seed",
    "service_assign_and_remove_referee",
)

# The live control of the default run: a page delete, a rescue writer and a service write; the
# sweep checks every writer in LIVE_WRITERS.
LIVE_REPRESENTATIVE = ("stage_delete", "rescue_run_edit", "result_propagation")

# Writers with a live counterpart: the same request still writes while the tournament is live.
LIVE_WRITERS = (
    "stage_delete",
    "league_delete",
    "team_delete",
    "person_delete",
    "league_delete_asks_first",
    "volunteer_import_confirm",
    "rescue_stage_create",
    "rescue_run_edit",
    "result_propagation",
)


def _archived_after_the_check(host_client, stage, names):
    failures = _exercise(
        {name: WRITERS[name] for name in names}, World(host_client, stage, archived=True)
    )
    assert not failures, "\n".join(failures)


def _live(host_client, stage, names):
    failures = _exercise(
        {name: WRITERS[name] for name in names}, World(host_client, stage, archived=False)
    )
    assert not failures, "\n".join(failures)


def test_representative_writers_refuse_an_archive_after_the_check(
    host_client, stage, dispatch_sees_live
):
    _archived_after_the_check(host_client, stage, REPRESENTATIVE_WRITERS)


@pytest.mark.sweep
def test_representative_writers_still_write_while_the_tournament_is_live(
    host_client, stage, dispatch_sees_live
):
    _live(host_client, stage, LIVE_REPRESENTATIVE)


@pytest.mark.sweep
def test_every_writer_refuses_an_archive_after_the_check(host_client, stage, dispatch_sees_live):
    _archived_after_the_check(host_client, stage, WRITERS)


@pytest.mark.sweep
def test_the_same_writers_still_write_while_the_tournament_is_live(
    host_client, stage, dispatch_sees_live
):
    _live(host_client, stage, LIVE_WRITERS)


# -- Fields & rooms panel and leagues: the "Changes are locked" page --------------------


def _locations_url(tournament):
    return reverse("tournament:locations", kwargs={"slug": tournament.slug})


def _add_url(tournament):
    return reverse("tournament:locations_add", kwargs={"slug": tournament.slug})


def _add_data(league=None, prefix="Field"):
    """The Add fields page's POST: one numbered soccer field, for ``league`` when given."""
    data = {"group": "soccer", "table_type": "1v1", "prefix": prefix, "count": "1"}
    return {**data, "leagues": [league.pk]} if league else data


@writers("field_create", "tournament_field_create")
def field_create_writes(w, name):
    yield w.tournament
    before = _pks(Field.objects)
    data = _add_data(w.league if name == "field_create" else None)
    _assert_locked_page(w.client.post(_add_url(w.tournament), data))
    assert _pks(Field.objects) == before


@writers("field_edit", "field_delete", "tournament_field_save", "tournament_field_delete")
def field_panel_writes(w, name):
    pitch = name[:20]  # Field.name holds 20 characters
    field = FieldFactory(tournament=w.tournament, name=pitch, table_type="other")
    yield w.tournament
    # Since #377 the panel's Save also sets the field's leagues; the tournament panel has none.
    action = "delete" if name.endswith("delete") else "save"
    data = {"action": action, "pk": field.pk, "name": "Renamed 1", "table_type": "2v2"}
    if name == "field_edit":
        data["leagues"] = [w.league.pk]
    _assert_locked_page(w.client.post(_locations_url(w.tournament), data))
    field.refresh_from_db()
    assert (field.name, field.table_type) == (pitch, "other")


@writer
def league_create(w):
    yield w.tournament
    url = reverse("tournament:league_create", kwargs={"slug": w.tournament.slug})
    data = {
        "name": "Late League",
        "abbrev": "LTE",
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }
    _assert_locked_page(w.client.post(url, data))
    assert not w.tournament.leagues.filter(abbrev="LTE").exists()


@writer
def tournament_delete(w):
    yield w.tournament
    url = reverse("tournament:delete", kwargs={"slug": w.tournament.slug})
    _assert_locked_page(w.client.post(url, {"confirm_slug": w.tournament.slug}))
    assert Tournament.objects.filter(pk=w.tournament.pk).exists()


@writer
def referee_import_confirm(w):
    upload = reverse("tournament:referee_import", kwargs={"slug": w.tournament.slug})
    row = {"first_name": "Tim", "last_name": "Roth", "eligible_leagues": "IR"}
    body = (",".join(COLUMNS) + "\n" + ",".join(row.get(c, "") for c in COLUMNS) + "\n").encode()
    response = w.client.post(upload, {"file": SimpleUploadedFile("refs.csv", body)})
    assert response.status_code == 200
    stash = w.client.session[f"referee_import:{w.tournament.pk}"]
    assert stash["summary"]["create"] == 1
    yield w.tournament
    before = _pks(Referee.objects)
    confirm = reverse("tournament:referee_import_confirm", kwargs={"slug": w.tournament.slug})
    _assert_locked_page(w.client.post(confirm, {"preview_id": stash["preview_id"]}))
    assert _pks(Referee.objects) == before


@writer
def person_page(w):
    referee = RefereeFactory(
        tournament=w.tournament, person__first_name="Ada", person__last_name="Lovelace"
    )
    yield w.tournament
    url = _tournament_url("person_edit", w.tournament, pk=referee.person_id)
    data = person_page_data(referee.person, first_name="Renamed")
    _assert_locked_page(w.client.post(url, data))
    assert Referee.objects.get(pk=referee.pk).person.first_name == "Ada"


def _tournament_url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


# -- Schedule changes: ScheduleChangeError, shown by the calendar's match panel -----------


@writer
def schedule_automatically(w):
    match = pending_match(w.stage)
    yield w.tournament
    response = resolve(w.client, match)
    assert response.status_code == 400
    assert ARCHIVED_MESSAGE in response.json()["error"]
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == (None, None, 0)


@writer
def match_importance(w):
    match = pending_match(w.stage)
    yield w.tournament
    response = set_importance(w.client, match, "important")
    assert response.status_code == 423
    match.refresh_from_db()
    assert (match.importance_override, match.version) == (None, 0)


def _stage_with_open_field():
    """A stage whose tournament could place a match: no referees needed, one open field."""
    stage = StageFactory()
    template = stage.league.tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    open_field(stage.league.tournament)
    return stage


@writer
def service_change_schedule(w):
    stage = StageFactory()
    tournament = stage.league.tournament
    match = pending_match(stage)
    field = FieldFactory(tournament=tournament)
    yield tournament  # ``match`` still carries the live tournament the view saw
    with pytest.raises(ScheduleChangeError, match="archived"):
        change_schedule([ScheduleChange(match, 0, at(tournament, 10), field)])
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == (None, None, 0)


@writer
def service_resolve_match(w):
    stage = _stage_with_open_field()
    match = pending_match(stage)
    yield stage.league.tournament
    with pytest.raises(ScheduleChangeError, match="archived"):
        resolve_match(match, version=0)
    match.refresh_from_db()
    assert (match.scheduled_start, match.version) == (None, 0)


@writer
def service_autoplace(w):
    stage = _stage_with_open_field()
    match = pending_match(stage)
    yield stage.league.tournament
    # ValueError is the refusal autoplace's views already render.
    with pytest.raises(ValueError, match="archived"):
        autoplace_stage(stage)
    match.refresh_from_db()
    assert match.scheduled_start is None


@writers("round_robin_generation", "swiss_generation", "single_elim_generation")
def fixture_generation(w, name):
    stage_type, generate, config = {
        "round_robin_generation": (STAGE_TYPE_ROUND_ROBIN, generate_fixtures, {}),
        "swiss_generation": (STAGE_TYPE_SWISS, generate_fixtures, {}),
        "single_elim_generation": (
            STAGE_TYPE_SINGLE_ELIM,
            generate_single_elim,
            {"se_bracket_size": 4},
        ),
    }[name]
    stage, _ = make_soccer_stage(stage_type, entries=4, **config)
    yield stage.league.tournament
    # FixtureGenerationError is the refusal the fixture and advance views already render.
    with pytest.raises(FixtureGenerationError, match="archived"):
        generate(stage)
    assert not Match.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


@writer
def service_auto_seed(w):
    stage = StageFactory()
    yield stage.league.tournament
    entries = _pks(StageEntry.objects.filter(stage=stage))
    # AutoSeedError is what the seeding and advance views already render.
    with pytest.raises(AutoSeedError, match="archived"):
        auto_seed_from_source(stage)
    assert _pks(StageEntry.objects.filter(stage=stage)) == entries


# -- Referee assignments: AssignmentError, flashed on the match edit page ---------------


def _scheduled(stage):
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    return MatchFactory(stage=stage, scheduled_start=start)


def _referee_url(name, match, **extra):
    kwargs = {"slug": match.stage.league.tournament.slug, "number": match.number, **extra}
    return reverse(f"soccer:{name}", kwargs=kwargs)


@writer
def referee_assign_view(w):
    scheduled = _scheduled(w.stage)
    referee = RefereeFactory(tournament=w.tournament)
    yield w.tournament
    before = _pks(MatchReferee.objects)
    response = w.client.post(
        _referee_url("match_referee_assign", scheduled),
        {"referee": referee.pk, "role": "main"},
        follow=True,
    )
    assert ARCHIVED_MESSAGE in [m.message for m in response.context["messages"]]
    assert _pks(MatchReferee.objects) == before
    assert Match.objects.get(pk=scheduled.pk).version == scheduled.version


@writer
def service_assign_and_remove_referee(w):
    stage = StageFactory()
    tournament = stage.league.tournament
    scheduled = _scheduled(stage)
    referee = RefereeFactory(tournament=tournament)
    assigned = MatchRefereeFactory(match=scheduled, referee=RefereeFactory(tournament=tournament))
    yield tournament
    with pytest.raises(AssignmentError, match="archived"):
        assign_referee(scheduled, referee)
    with pytest.raises(AssignmentError, match="archived"):
        remove_referee(scheduled, assigned.pk)
    assert _pks(MatchReferee.objects.filter(match=scheduled)) == [assigned.pk]


# Referee and conflict writes (#382) take the same lock as assign and remove.


@writer
def service_update_conflicts(w):
    tournament = StageFactory().league.tournament
    referee = RefereeFactory(tournament=tournament)
    team = TeamFactory(league=LeagueFactory(tournament=tournament))
    yield tournament
    with pytest.raises(TournamentArchived):
        update_conflicts(referee, add=[team.pk])
    assert not RefereeTeamConflict.objects.filter(referee=referee).exists()


# -- Stage entries: ``_lock_stage_for_write`` takes the tournament lock before the stage ---


def _stage_url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"tournament:{name}", kwargs={**kwargs, **extra})


def _entries(stage):
    return sorted(stage.entries.values_list("pk", "team_id", "status", "group", "seed"))


@writers(
    "entry_withdraw",
    "entry_activate",
    "entry_create",
    "entry_delete",
    "entry_reset_to_source",
    "entry_bulk_update",
)
def stage_entry_writes(w, name):
    stage = w.stage
    entry = StageEntryFactory(stage=stage, team=TeamFactory(league=w.league))
    spare = TeamFactory(league=w.league)
    if name == "entry_activate":
        with unlogged_writes("test data: a withdrawn entry"):
            StageEntry.objects.filter(pk=entry.pk).update(status=StageEntry.Status.WITHDRAWN)
    url, data = {
        "entry_withdraw": (_stage_url("entry_withdraw", stage, eid=entry.pk), {}),
        "entry_activate": (_stage_url("entry_activate", stage, eid=entry.pk), {}),
        "entry_create": (_stage_url("entry_create", stage), {"team": spare.pk}),
        "entry_delete": (_stage_url("entry_delete", stage, eid=entry.pk), {}),
        "entry_reset_to_source": (_stage_url("entry_populate_from_source", stage), {}),
        # The Fixtures page's inline group and seed save (#416).
        "entry_bulk_update": (
            _stage_url("entry_bulk_update", stage),
            {
                "form-TOTAL_FORMS": "1",
                "form-INITIAL_FORMS": "1",
                "form-MIN_NUM_FORMS": "0",
                "form-MAX_NUM_FORMS": "1000",
                "form-0-id": str(entry.pk),
                "form-0-group": "2",
                "form-0-seed": "2",
                "form-0-token": stage_entry_tokens([entry])[entry],
            },
        ),
    }[name]
    yield w.tournament
    before = _entries(stage)
    _assert_locked_page(w.client.post(url, data))
    assert _entries(stage) == before


@writer
def stage_unfreeze(w):
    stage = StageFactory(league=w.league)  # its own stage: freezing it must not touch the others
    entry = StageEntryFactory(stage=stage)
    with unlogged_writes("test data: a frozen entry"):
        StageEntry.objects.filter(pk=entry.pk).update(frozen_at=timezone.now())
    match = MatchFactory(stage=stage)
    yield w.tournament
    _assert_locked_page(w.client.post(_stage_url("stage_unfreeze", stage)))
    entry.refresh_from_db()
    assert entry.frozen_at is not None
    assert Match.objects.filter(pk=match.pk).exists()


# -- Stages step: saving the series locks the tournament first -----------------------------


@writer
def stage_series_save(w):
    yield w.tournament
    before = _pks(w.league.stages)
    url = reverse("tournament:stage_series", kwargs={"slug": w.tournament.slug})
    a = w.league.abbrev
    response = w.client.post(
        url,
        {
            "save_league": a,
            f"s.{a}.0.name": "Swiss",
            f"s.{a}.0.kind": "swiss",
            f"s.{a}.0.rounds": 1,
        },
    )
    _assert_locked_page(response)
    assert _pks(w.league.stages) == before


# -- Result writes: ``commit_match_result_cas`` takes the tournament lock first ---------


def _soccer_url(name, match):
    kwargs = {"slug": match.stage.league.tournament.slug, "number": match.number}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def _result(match):
    match.refresh_from_db()
    return (match.status, match.home_goals, match.away_goals, match.version)


def _result_post():
    return {
        "status": "completed",
        "home_goals": "2",
        "away_goals": "1",
        "forfeit_side": "",
        "comment": "",
    }


@writer
def match_edit_result(w):
    match = MatchFactory(stage=w.stage)
    yield w.tournament
    before = _result(match)
    data = {"version": match.version, **_result_post()}
    _assert_locked_page(w.client.post(_soccer_url("match_edit", match), data))
    assert _result(match) == before


@writer
def results_grid(w):
    match = MatchFactory(stage=w.stage)
    yield w.tournament
    before = _result(match)
    body = {"home_goals": 2, "away_goals": 1, "version": match.version}
    response = w.client.post(
        _soccer_url("match_result_json", match),
        data=json.dumps(body),
        content_type="application/json",
    )
    _assert_locked_json(response)
    assert _result(match) == before


@writer
def match_reopen(w):
    match = report_match(MatchFactory(stage=w.stage), 3, 1)
    yield w.tournament
    before = _result(match)
    response = w.client.post(_soccer_url("match_reopen", match), {"version": match.version})
    _assert_locked_page(response)
    assert _result(match) == before


def _final_and_semi():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=4)
    bracket = {m.code.rsplit(":", 1)[1]: m for m in generate_single_elim(stage)}
    return bracket["F"], report_match(bracket["SF1"], 3, 1)


@writer
def result_propagation(w):
    final, sf1 = _final_and_semi()
    yield final.stage.league.tournament
    propagated = resolve_downstream_placeholders_best_effort(
        sf1, actor=None, expected_feeder_version=sf1.version
    )
    final.refresh_from_db()
    # False tells the caller to warn: the archived bracket keeps its placeholder.
    assert propagated is (not w.archived)
    assert (final.home_team_id is None) is w.archived


@writer
def referee_app_link_mint(w):
    match = MatchFactory(stage=w.stage)
    yield w.tournament
    before = _pks(MatchCapabilityToken.objects)
    _assert_locked_page(w.client.post(_soccer_url("match_referee_app", match)))
    assert _pks(MatchCapabilityToken.objects) == before


@writer
def referee_app_link_revoke(w):
    match = MatchFactory(stage=w.stage)
    token, _raw = MatchCapabilityToken.mint(
        match=match, created_by=UserFactory(), ttl=datetime.timedelta(hours=3)
    )
    yield w.tournament
    _assert_locked_page(w.client.post(_soccer_url("match_referee_app_revoke", match)))
    token.refresh_from_db()
    assert token.revoked_at is None


# -- Deletes through ``ConfirmDeleteView``: the tournament lock comes before the row lock


def _delete_target(name, w):
    """The object, its delete url and post data; each writer deletes an object of its own."""
    if name == "stage_delete":
        stage = StageFactory(league=w.league)
        return stage, _stage_url(name, stage), {}
    if name == "league_delete":
        league = LeagueFactory(tournament=w.tournament)
        kwargs = {"slug": w.tournament.slug, "abbrev": league.abbrev}
        return league, reverse(f"tournament:{name}", kwargs=kwargs), {"confirm": "1"}
    if name == "team_delete":
        team = TeamFactory(league=w.league)
        kwargs = {"slug": w.tournament.slug, "abbrev": w.league.abbrev, "pk": team.pk}
        return team, reverse(f"tournament:{name}", kwargs=kwargs), {}
    volunteer = PersonFactory(tournament=w.tournament)
    return volunteer, _tournament_url(name, w.tournament, pk=volunteer.pk), {}


@writers("stage_delete", "league_delete", "team_delete", "person_delete")
def deletes(w, name):
    obj, url, data = _delete_target(name, w)
    yield w.tournament
    response = w.client.post(url, data)
    exists = type(obj).objects.filter(pk=obj.pk).exists()
    if w.archived:
        _assert_locked_page(response)
        assert exists
    else:
        assert response.status_code == 302
        assert not exists


@writer
def league_delete_asks_first(w):
    league = LeagueFactory(tournament=w.tournament)
    StageFactory(league=league)  # setup: the delete asks before it deletes
    yield w.tournament
    url = reverse(
        "tournament:league_delete", kwargs={"slug": w.tournament.slug, "abbrev": league.abbrev}
    )
    response = w.client.post(url)
    if w.archived:
        _assert_locked_page(response)
    else:
        assert "<li>1 stage</li>" in response.content.decode()
    assert League.objects.filter(pk=league.pk).exists()


# -- CSV import confirms: the tournament lock comes before the league / volunteer rows --


@writer
def team_import_confirm(w):
    upload = reverse(
        "tournament:team_import", kwargs={"slug": w.tournament.slug, "abbrev": w.league.abbrev}
    )
    body = b"name,country,seed,start_number,mentor_name,mentor_email,members\nLate,,,,,,\n"
    csv_file = SimpleUploadedFile("teams.csv", body, content_type="text/csv")
    assert w.client.post(upload, {"csv_file": csv_file}).status_code == 200
    yield w.tournament
    before = _pks(w.league.teams)
    _assert_locked_page(_confirm_preview(w.client, w.league))
    assert _pks(w.league.teams) == before


@writer
def volunteer_import_confirm(w):
    names = {"first_name": "Ada", "last_name": "Late"}
    header = ",".join(VOLUNTEER_COLUMNS)
    row = ",".join(names.get(column, "") for column in VOLUNTEER_COLUMNS)
    csv_file = SimpleUploadedFile("volunteers.csv", f"{header}\n{row}\n".encode())
    upload = _tournament_url("people_import", w.tournament)
    assert w.client.post(upload, {"csv_file": csv_file}).status_code == 200
    yield w.tournament
    before = _pks(Person.objects)
    response = post_confirm(w.client, w.tournament)
    if w.archived:
        _assert_locked_page(response)
        assert _pks(Person.objects) == before
    else:
        assert response.status_code == 302
        assert Person.objects.filter(last_name="Late").exists()


# -- Rescue writers that lock a run, map, league or profile row take the tournament lock first


def _rescue_stage(tournament, abbrev, stage_type=RESCUE_STAGE_TYPE_LINE):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE, abbrev=abbrev)
    return StageFactory(league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type)


def _rescue_url(name, stage, **extra):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    return reverse(f"rescue:{name}", kwargs={**kwargs, **extra})


@writer
def rescue_stage_create(w):
    league = LeagueFactory(tournament=w.tournament, league_type=League.Type.RESCUE, abbrev="RSC")
    yield w.tournament
    url = reverse("rescue:stage_create", kwargs={"slug": w.tournament.slug, "abbrev": "RSC"})
    response = w.client.post(url, {"name": "Line run", "stage_type": RESCUE_STAGE_TYPE_LINE})
    if w.archived:
        _assert_locked_page(response)
        assert not league.stages.exists()
    else:
        assert response.status_code == 302
        assert league.stages.filter(name="Line run").exists()


@writer
def rescue_run_edit(w):
    stage = _rescue_stage(w.tournament, "RUN")
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=42)
    yield w.tournament
    response = w.client.post(
        _rescue_url("stage_run_edit", stage, run_pk=run.pk),
        {
            "field": run.field_id,
            "map": run.map_id,
            "status": RescueRun.Status.SCORED,
            "score": 7,
            "time_seconds": 0,
            "adjustment": 0,
            "version": run_version(run),
        },
    )
    run.refresh_from_db()
    if w.archived:
        _assert_locked_page(response)
        assert run.score == 42
    else:
        assert response.status_code == 302
        assert run.score == 7


@writer
def rescue_judge(w):
    stage = _rescue_stage(w.tournament, "JUDGE", RESCUE_STAGE_TYPE_SIMULATION)
    run = RescueRunFactory(stage=stage, map=None, status=RescueRun.Status.PENDING)
    yield w.tournament
    response = w.client.post(
        _rescue_url("stage_run_judge_simulation", stage, run_pk=run.pk), {"score": 10}
    )
    _assert_locked_page(response)
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.PENDING, 0)


@writer
def rescue_runs_page_save(w):
    stage = _rescue_stage(w.tournament, "RUNS")
    url = _rescue_url("stage_runs", stage)
    team = TeamFactory(league=stage.league)
    rescue_round = RescueRoundFactory(stage=stage)
    field = RescueFieldFactory(tournament=w.tournament)
    map_ = RescueMapFactory(stage=stage)
    start = w.tournament.start_date.isoformat()
    preview = w.client.post(
        url,
        {
            "action": "generate",
            "teams": [team.pk],
            "rounds": [rescue_round.pk],
            "fields_": [field.pk],
            "maps": [map_.pk],
            "break_minutes": 0,
            "start_time": f"{start}T09:00",
            "schedule_mode": "scrambled",
        },
    )
    assert json.loads(preview.context["items_json"])  # a real plan, which a Save would write
    yield w.tournament
    response = w.client.post(
        url,
        {
            "action": "save",
            "source": "generated",
            "items": preview.context["items_json"],
            "plan_state": preview.context["plan_state"],
        },
    )
    _assert_locked_page(response)
    assert not RescueRun.objects.filter(stage=stage).exists()


@writers("stage_map_editor", "stage_map_import")
def rescue_map_writes(w, name):
    stage = _rescue_stage(w.tournament, name.removeprefix("stage_map_").upper())
    map_ = RescueMapFactory(stage=stage, name="Original")
    yield w.tournament
    response = w.client.post(_rescue_url(name, stage, map_pk=map_.pk), {"name": "Renamed"})
    _assert_locked_page(response)
    map_.refresh_from_db()
    assert map_.name == "Original"


@writers("stage_map_check_tick", "stage_map_ready")
def rescue_map_check_writes(w, name):
    stage = _rescue_stage(w.tournament, name.removeprefix("stage_map_").upper())
    map_ = RescueMapFactory(stage=stage, name="Original")
    yield w.tournament
    url = _rescue_url(name, stage, map_pk=map_.pk)
    if name == "stage_map_check_tick":  # JSON in, so JSON out
        body = json.dumps({"tiles": ["0,0,0"], "ticked": True})
        _assert_locked_json(w.client.post(url, body, content_type="application/json"))
    else:
        _assert_locked_page(w.client.post(url, {"action": "draft"}))
    map_.refresh_from_db()
    assert not map_.course_check and not map_.is_finished


# -- Writers that answer differently, one test each -------------------------------------


@pytest.mark.sweep
def test_league_reorder_answers_json_callers_in_their_shape(host_client, tournament, monkeypatch):
    leagues = [LeagueFactory(tournament=tournament, abbrev=f"O{n}", order=n) for n in (1, 2, 3)]
    monkeypatch.setattr("core.mixins.archive_lock", lambda *args, **kwargs: None)
    _archive(tournament)
    url = reverse("tournament:league_reorder", kwargs={"slug": tournament.slug})
    body = json.dumps({"ordered_ids": [lg.pk for lg in reversed(leagues)]})
    response = host_client.post(url, data=body, content_type="application/json")
    _assert_locked_json(response)
    assert [League.objects.get(pk=lg.pk).order for lg in leagues] == [1, 2, 3]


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
    data = {"version": match.version, **_result_post()}
    response = host_client.post(_soccer_url("match_edit", match), data, follow=True)
    text = response.content.decode()
    assert "was archived just now" in text and "Please contact an organizer" not in text
    assert _result(match)[:3] == (Match.Status.COMPLETED, 2, 1)


@pytest.mark.sweep
def test_autoplace_view_answers_an_archive_after_dispatch_with_423(
    host_client, stage, dispatch_sees_live
):
    # It used to reach ``TournamentArchived`` unhandled in its pre-run check: a 500.
    match = pending_match(stage)
    _archive(stage.league.tournament)
    _assert_locked_page(host_client.post(_stage_url("stage_autoplace_confirm", stage)))
    match.refresh_from_db()
    assert match.scheduled_start is None


def test_stage_reorder_rechecks_the_archive_under_the_lock(host_client, league, dispatch_sees_live):
    stages = [StageFactory(league=league, order=n) for n in (1, 2)]
    url = reverse(
        "tournament:stage_reorder",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )

    def reorder(ordered):
        body = json.dumps({"ordered_ids": [s.pk for s in ordered]})
        return host_client.post(url, data=body, content_type="application/json")

    assert reorder(reversed(stages)).status_code == 204
    assert [Stage.objects.get(pk=s.pk).order for s in stages] == [2, 1]
    _archive(league.tournament)
    _assert_locked_json(reorder(stages))  # would put them back as they were
    assert [Stage.objects.get(pk=s.pk).order for s in stages] == [2, 1]
