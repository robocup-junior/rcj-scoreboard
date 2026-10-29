"""PostgreSQL races between the archive toggle and writers that lock the tournament (#213).

The main thread plays ``TournamentArchiveView``: it locks the tournament row and archives
it. The writer runs in a second thread; its dispatch check still reads the live row. Once
``pg_locks`` shows the writer waiting, the archive commits, and the writer must refuse.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction
from django.urls import reverse

from core.models import League, StageEntry, Tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.models import RescueField, RescueRound, RescueRun
from rescue.run_writes import run_version
from rescue.tests.factories import RescueRunFactory
from soccer.fixtures import FixtureGenerationError, generate_fixtures, generate_single_elim
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    FieldAvailability,
    Match,
)
from soccer.services import AutoSeedError, auto_seed_from_source
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def _wait_until_blocked(pid, timeout=10):
    deadline = time.monotonic() + timeout
    with connection.cursor() as cursor:
        while time.monotonic() < deadline:
            cursor.execute("SELECT count(*) FROM pg_locks WHERE pid = %s AND NOT granted", [pid])
            if cursor.fetchone()[0]:
                return
            time.sleep(0.02)
    raise AssertionError("the writer never waited on a lock")


def race(tournament, write, *, archive=True, while_blocked=None):
    """Run ``write`` in a thread while this thread holds the tournament row lock.

    With ``archive``, the locked row is archived the way ``TournamentArchiveView`` does
    it. ``while_blocked`` runs once the writer waits on a lock, before the lock is
    released. Returns what ``write`` returned.
    """
    started = threading.Event()
    pid = {}

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid["writer"] = cursor.fetchone()[0]
            started.set()
            return write()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
            if archive:
                locked.is_archived = True
                locked.save(update_fields=["is_archived", "updated_at"])
            future = pool.submit(run)
            assert started.wait(timeout=5)
            _wait_until_blocked(pid["writer"])
            if while_blocked is not None:
                while_blocked()
        return future.result(timeout=10)


def test_tournament_edit_refuses_an_archive_that_commits_while_it_waits(host_client, tournament):
    url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    payload = {
        "name": "Renamed",
        "slug": tournament.slug,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "description": tournament.description,
    }
    response = race(tournament, lambda: host_client.post(url, payload))
    assert response.status_code == 423
    tournament.refresh_from_db()
    assert tournament.is_archived
    assert tournament.name != "Renamed"


def test_admin_field_leagues_edit_waits_for_the_tournament_lock(admin_client, tournament):
    # The CatiGoal committer reads which fields a league may use under the tournament
    # lock; a restriction must not land while it holds that lock.
    field = FieldFactory(tournament=tournament)
    other = LeagueFactory(tournament=tournament)
    url = reverse("admin:core_field_change", args=[field.pk])
    data = {
        "tournament": tournament.pk,
        "name": field.name,
        "short_name": field.short_name,
        "leagues": [other.pk],
    }

    def still_unrestricted():
        assert not field.leagues.exists()

    response = race(
        tournament,
        lambda: admin_client.post(url, data),
        archive=False,
        while_blocked=still_unrestricted,
    )
    assert response.status_code == 302
    assert list(field.leagues.all()) == [other]


def test_field_edit_refuses_an_archive_that_commits_while_it_waits(host_client, league):
    field = FieldFactory(tournament=league.tournament, name="Main Pitch")
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": field.pk}
    url = reverse("tournament:field_edit", kwargs=kwargs)
    response = race(
        league.tournament, lambda: host_client.post(url, {"name": "Renamed", "short_name": "RN"})
    )
    assert response.status_code == 423
    field.refresh_from_db()
    assert field.name == "Main Pitch"


def test_availability_create_refuses_an_archive_that_commits_while_it_waits(host_client, league):
    field = FieldFactory(tournament=league.tournament)
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": field.pk}
    url = reverse("tournament:availability_create", kwargs=kwargs)
    data = {
        "date": league.tournament.start_date.isoformat(),
        "starts_at": "09:00",
        "ends_at": "12:00",
    }
    response = race(league.tournament, lambda: host_client.post(url, data))
    assert response.status_code == 423
    assert not FieldAvailability.objects.exists()


def _raised(call):
    try:
        call()
    except Exception as exc:  # the refusal is the result under test
        return exc
    return None


@pytest.mark.parametrize("stage_type", [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS])
def test_fixture_generation_refuses_an_archive_that_commits_while_it_waits(stage_type):
    stage, _ = make_soccer_stage(stage_type, entries=4)
    exc = race(stage.league.tournament, lambda: _raised(lambda: generate_fixtures(stage)))
    assert isinstance(exc, FixtureGenerationError) and "archived" in str(exc)
    assert not Match.objects.filter(stage=stage).exists()


def test_auto_seed_refuses_an_archive_that_commits_while_it_waits(stage):
    exc = race(stage.league.tournament, lambda: _raised(lambda: auto_seed_from_source(stage)))
    assert isinstance(exc, AutoSeedError) and "archived" in str(exc)


@pytest.mark.parametrize(("plural", "model"), [("rounds", RescueRound), ("fields", RescueField)])
def test_rescue_single_add_refuses_an_archive_that_commits_while_it_waits(
    host_client, tournament, plural, model
):
    url = reverse(f"rescue:{plural}", kwargs={"slug": tournament.slug})
    response = race(tournament, lambda: host_client.post(url, {"name": "Late 1"}))
    assert response.status_code == 423
    assert not model.objects.filter(tournament=tournament).exists()


# -- Remaining write paths (the sweep after #401) ----------------------------------------


def test_stage_entry_withdraw_refuses_an_archive_that_commits_while_it_waits(host_client, stage):
    entry = StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    kwargs = {
        "slug": stage.league.tournament.slug,
        "abbrev": stage.league.abbrev,
        "pk": stage.pk,
        "eid": entry.pk,
    }
    url = reverse("tournament:entry_withdraw", kwargs=kwargs)
    response = race(stage.league.tournament, lambda: host_client.post(url))
    assert response.status_code == 423
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE


def _soccer_url(name, match):
    kwargs = {"slug": match.stage.league.tournament.slug, "code": match.code}
    return reverse(f"soccer:{name}", kwargs=kwargs)


def test_results_grid_refuses_an_archive_that_commits_while_it_waits(host_client, stage):
    match = MatchFactory(stage=stage)
    body = json.dumps({"home_goals": 2, "away_goals": 1, "version": match.version})
    url = _soccer_url("match_result_json", match)
    response = race(
        stage.league.tournament,
        lambda: host_client.post(url, data=body, content_type="application/json"),
    )
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.SCHEDULED, None)


def test_match_reopen_refuses_an_archive_that_commits_while_it_waits(host_client, stage):
    match = report_match(MatchFactory(stage=stage), 3, 1)
    url = _soccer_url("match_reopen", match)
    response = race(
        stage.league.tournament, lambda: host_client.post(url, {"version": match.version})
    )
    assert response.status_code == 423
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.COMPLETED, 3)


def test_result_propagation_skips_an_archive_that_commits_while_it_waits():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=4)
    bracket = {m.code.rsplit(":", 1)[1]: m for m in generate_single_elim(stage)}
    final, sf1 = bracket["F"], report_match(bracket["SF1"], 3, 1)
    propagated = race(
        stage.league.tournament,
        lambda: resolve_downstream_placeholders_best_effort(
            sf1, actor=None, expected_feeder_version=sf1.version
        ),
    )
    assert propagated is False
    final.refresh_from_db()
    assert final.home_team_id is None


def test_rescue_run_edit_refuses_an_archive_that_commits_while_it_waits(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type=League.Type.RESCUE, abbrev="RSC")
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    run = RescueRunFactory(stage=stage, status=RescueRun.Status.SCORED, score=42)
    url = reverse(
        "rescue:stage_run_edit",
        kwargs={"slug": tournament.slug, "abbrev": "RSC", "pk": stage.pk, "run_pk": run.pk},
    )
    data = {"action": "reset", "version": run_version(run)}
    response = race(tournament, lambda: host_client.post(url, data))
    assert response.status_code == 423
    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 42)


def test_contact_edit_cannot_restore_data_after_the_archive_purge(host_client, league):
    # The archive purges under the lock; a contact edit that was already waiting refuses.
    from django.utils.timezone import now

    from core.contact_retention import purge_unconsented_messaging
    from core.models import TeamContact

    team = TeamFactory(league=league, name="Wolves")
    contact = TeamContact.objects.create(
        team=team, email="a@example.test", discord_handle="wolf", consent_at=now()
    )
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": team.pk}
    data = {
        "name": "Wolves",
        "country": "SK",
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "1",
        "contacts-0-id": str(contact.pk),
        "contacts-0-kind": "member",
        "contacts-0-email": "a@example.test",
        "contacts-0-discord_handle": "wolf",
        "contacts-0-consent": "on",
    }
    response = race(
        league.tournament,
        lambda: host_client.post(reverse("tournament:team_edit", kwargs=kwargs), data),
        while_blocked=lambda: purge_unconsented_messaging(league.tournament),
    )
    assert response.status_code == 423
    contact.refresh_from_db()
    assert contact.discord_handle == ""
