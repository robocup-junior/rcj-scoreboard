"""PostgreSQL races between the archive toggle and writers that lock the tournament (#213).

The main thread plays ``TournamentArchiveView``: it locks the tournament row and archives
it. The writer runs in a second thread; its dispatch check still reads the live row. Once
``pg_locks`` shows the writer waiting, the archive commits, and the writer must refuse.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection, transaction
from django.urls import reverse

from core.models import Tournament
from core.tests.factories import FieldFactory, LeagueFactory
from rescue.models import RescueField, RescueRound
from soccer.fixtures import FixtureGenerationError, generate_fixtures
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, FieldAvailability, Match
from soccer.services import AutoSeedError, auto_seed_from_source
from soccer.tests.factories import make_soccer_stage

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
