"""Archived tournaments are read-only: every tournament-scoped write answers 423 Locked."""

import datetime
import io
import threading

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from core.models import RegionAdmin, Team, Tournament
from core.tests.archive_lock_helpers import Snapshot
from core.tests.factories import TeamFactory, UserFactory
from core.views.catigoal_import import SESSION_KEY, CatigoalRefreshView
from soccer.api import views as api_views
from soccer.models import Match
from soccer.tests.catigoal_fixtures import fake_fetch
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _archive(tournament):
    tournament.is_archived = True
    tournament.save()


# Every route x method x caller is swept in core/tests/test_archive_lock.py; these pin
# single behaviours by hand.


@pytest.mark.sweep
def test_a_write_to_an_archived_tournament_is_locked_after_the_role_check(
    client_for, tournament, stage
):
    """One page of writes, every facet of the lock: reads, role check first, 423, no row, 405."""
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert client_for("host").get(url).status_code == 200, "reads still work"
    assert_access(client_for, url, method="post", anon="login", viewer=404, referee=403, host=423)
    contacts = {"contacts-TOTAL_FORMS": "0", "contacts-INITIAL_FORMS": "0"}
    response = client_for("host").post(url, {"name": "Late Entry", "country": "SK", **contacts})
    assert response.status_code == 423
    assert b"read-only" in response.content
    assert not stage.league.teams.filter(name="Late Entry").exists()
    # Nothing could be written, so the lock must not mask Django's method check.
    progress = reverse(
        "soccer:stage_progress", kwargs={"slug": tournament.slug, "abbrev": "IR", "pk": stage.pk}
    )
    assert client_for("host").post(progress).status_code == 405


def test_json_callers_get_a_json_lock_and_the_match_jump_still_works(
    scorer_client, tournament, match
):
    _archive(tournament)
    url = reverse(
        "soccer:match_result_json", kwargs={"slug": tournament.slug, "number": match.number}
    )
    response = scorer_client.post(
        url,
        data={"home_goals": 1, "away_goals": 0, "version": match.version},
        content_type="application/json",
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}
    match.refresh_from_db()
    assert match.status == match.Status.SCHEDULED
    jump = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})
    response = scorer_client.post(jump, {"number": match.number})
    assert response.status_code == 302
    assert response.url == reverse(
        "soccer:match_edit", kwargs={"slug": tournament.slug, "number": match.number}
    )


def _logged_time(value):
    """auditlog writes datetimes as naive UTC text."""
    return datetime.datetime.fromisoformat(value).replace(tzinfo=datetime.UTC)


def _toggle_entries(tournament):
    """The tournament's field updates that toggle the archive (a new tournament's default role
    list is logged as an update of its own)."""
    return LogEntry.objects.get_for_object(tournament).filter(
        action=LogEntry.Action.UPDATE, changes__has_key="is_archived"
    )


@pytest.mark.sweep
def test_the_archive_switch_is_an_audited_event_with_a_banner_and_a_stale_tab_guard(
    client_for, host_client, host, tournament, league
):
    """One host walks the whole switch (the access matrix checks every caller on the route)."""
    url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    team_list = reverse("tournament:team_list", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    scorer, referee = client_for("scorer"), client_for("referee")  # made before the log is counted
    base = LogEntry.objects.count()

    assert b'name="archive" value="1"' in host_client.get(url).content, "offers archiving"
    assert b'id="archived-banner"' not in host_client.get(dashboard).content, "live: no banner"
    stale = host_client.post(url, {"archive": "0"})
    assert stale.status_code == 302, "a stale tab posting the state in place"
    assert scorer.post(url, {"archive": "1"}).status_code in (403, 404)
    tournament.refresh_from_db()
    assert (tournament.is_archived, tournament.archived_at) == (False, None)

    response = host_client.post(url, {"archive": "1"})
    assert response.url == dashboard
    tournament.refresh_from_db()
    stamp = tournament.archived_at
    assert tournament.is_archived is True
    assert stamp is not None
    # The team list has no dashboard Archive button, so only the banner can link it.
    page = host_client.get(team_list).content
    assert b'id="archived-banner"' in page and url.encode() in page, "host banner links unarchive"
    assert url.encode() not in referee.get(team_list).content, "referee: no link"
    assert host_client.post(url, {"archive": "1"}).status_code == 302, "stale tab"
    tournament.refresh_from_db()
    assert tournament.archived_at == stamp, "a stale tab does not restamp"
    assert host_client.post(url).status_code == 400, "a missing direction is rejected"

    body = host_client.get(url).content
    assert b"Unarchive " in body
    assert b'name="archive" value="0"' in body
    host_client.post(url, {"archive": "0"})
    tournament.refresh_from_db()
    assert (tournament.is_archived, tournament.archived_at) == (False, None)
    assert host_client.post(url, {"archive": "0"}).status_code == 302, "stale tab"

    # Exactly the two toggles: nothing else is logged on the way, stale posts included.
    assert LogEntry.objects.count() == base + 2
    archived, unarchived = _toggle_entries(tournament).order_by("timestamp", "pk")
    for entry in (archived, unarchived):
        assert entry.actor == host
        assert entry.content_type == ContentType.objects.get_for_model(Tournament)
        assert entry.object_pk == str(tournament.pk)
    # Archiving also records the policy it ran under (deletion is off here); unarchiving
    # leaves that record alone.
    assert set(archived.changes_dict) == {"is_archived", "archived_at", "archived_without_deletion"}
    assert archived.changes_dict["archived_without_deletion"] == ["False", "True"]
    assert set(unarchived.changes_dict) == {"is_archived", "archived_at"}
    assert archived.changes_dict["is_archived"] == ["False", "True"]
    assert unarchived.changes_dict["is_archived"] == ["True", "False"]
    old, new = archived.changes_dict["archived_at"]
    assert old == "None"
    assert _logged_time(new) == stamp
    assert unarchived.changes_dict["archived_at"][1] == "None"
    assert _logged_time(unarchived.changes_dict["archived_at"][0]) == stamp

    activity = pytest.importorskip(
        "core.activity.page", reason="the tournament Activity page comes with #344"
    )
    shown = activity.tournament_entries(tournament).filter(
        content_type=ContentType.objects.get_for_model(Tournament),
        action=LogEntry.Action.UPDATE,
        changes__has_key="is_archived",
    )
    assert [e.changes_dict["is_archived"] for e in shown.order_by("timestamp", "pk")] == [
        ["False", "True"],
        ["True", "False"],
    ]


# -- writers outside the web views ---------------------------------------------------


def _submit_result(client, match, raw_token, key="k1"):
    return client.post(
        reverse("soccer_api:match_result"),
        data={"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": key},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw_token}",
    )


class TestRefereeApi:
    """The token API has no session or mixin: MatchResultAPIView checks the flag itself."""

    @pytest.mark.sweep
    def test_an_archive_refuses_new_submissions_but_answers_a_replay_as_before(
        self, client, tournament, stage, tmp_path, monkeypatch
    ):
        match = MatchFactory(stage=stage)
        raw_token = mint_scorer_token(match)[1]
        first = _submit_result(client, match, raw_token)
        assert first.status_code == 200
        _archive(tournament)
        snapshot = Snapshot(tmp_path)
        replay = _submit_result(client, match, raw_token)
        assert (replay.status_code, replay.json()) == (200, first.json())
        # A new key is new work, which the archive refuses and writes nothing for.
        new = _submit_result(client, match, raw_token, key="k2")
        assert new.status_code == 423
        assert new.json() == {"ok": False, "reason": "archived"}
        assert snapshot.changes() == []

        # An archive landing after authentication still stops the write.
        tournament.is_archived = False
        tournament.save()
        other = MatchFactory(stage=stage)
        other_token = mint_scorer_token(other)[1]
        real_validate = api_views.shadow_validate_match_payload

        def archive_then_validate(m, payload):
            _archive(Tournament.objects.get(pk=tournament.pk))
            return real_validate(m, payload)

        monkeypatch.setattr(api_views, "shadow_validate_match_payload", archive_then_validate)
        snapshot = Snapshot(tmp_path)
        assert _submit_result(client, other, other_token).status_code == 423
        # Only the archive itself (and its audit entry) landed.
        changed = {line.split(":", 1)[0] for line in snapshot.changes()}
        assert changed == {"core.tournament", "auditlog.logentry"}
        other.refresh_from_db()
        assert other.status == Match.Status.SCHEDULED


CATIGOAL_CLI_FETCH = "soccer.management.commands.import_catigoal.fetch_feed"
CATIGOAL_WEB_FETCH = "core.views.catigoal_import.fetch_feed"


class TestCatigoal:
    """``commit_plan`` refuses an archived tournament for all three entry points."""

    @pytest.fixture(autouse=True)
    def feed(self, monkeypatch):
        monkeypatch.setattr(CATIGOAL_CLI_FETCH, fake_fetch)
        monkeypatch.setattr(CATIGOAL_WEB_FETCH, fake_fetch)

    @pytest.fixture
    def region_admin(self, client):
        user = UserFactory(email="importer@example.test")
        RegionAdmin.objects.create(user=user, region="germany")
        client.force_login(user)
        return "germany"

    def _cli(self, **options):
        call_command(
            "import_catigoal",
            "RCJE26",
            region="germany",
            actor_email="importer@example.test",
            stdout=io.StringIO(),
            **options,
        )
        return Tournament.objects.get(slug="rcje26")

    def _stash(self, client, region):
        """What the import preview leaves in the session (the preview itself plans a whole
        import again, which this test does not need)."""
        session = client.session
        session[SESSION_KEY] = {
            "raw_slug": "RCJE26",
            "region_slug": region,
            "timezone": "",
            "default_country": "",
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "is_public": False,
            "replace_imported": False,
            "import_scores": True,
        }
        session.save()

    def test_every_entry_point_refuses_an_archived_tournament(
        self, client, region_admin, tmp_path, monkeypatch
    ):
        tournament = self._cli()
        _archive(tournament)
        self._stash(client, region_admin)
        superuser = Client()
        superuser.force_login(UserFactory(is_superuser=True))
        snapshot = Snapshot(tmp_path)
        with pytest.raises(CommandError, match="archived"):
            self._cli(import_scores=True)
        response = client.post("/tournaments/import-catigoal/confirm/")
        assert response.status_code == 302
        assert "archived" in " ".join(str(m) for m in get_messages(response.wsgi_request))
        refresh = reverse("tournament:catigoal_refresh", kwargs={"slug": tournament.slug})
        assert superuser.post(refresh).status_code == 423, "the view's own lock"
        # Without the view's own 423, the committer is the lock.
        monkeypatch.setattr(CatigoalRefreshView, "allow_when_archived", True, raising=False)
        response = superuser.post(refresh)
        assert response.status_code == 302
        assert "archived" in " ".join(str(m) for m in get_messages(response.wsgi_request))
        assert snapshot.changes() == []


# Every project management command, with what it does to an archived tournament.
COMMANDS = {
    "translations": "allowed: works on the files in locale/, no database rows",
    "backup_nightly": "allowed: pg_dump reads all tournaments without changing any rows",
    "check_media": (
        "allowed: only reads stored file names and checks storage, no rows change "
        "(core/tests/test_artwork_files.py)"
    ),
    "import_catigoal": "refused: commit_plan raises ImportConflict (TestCatigoal)",
    "seed_demo": "refused: CommandError (soccer/tests/test_seed_demo_command.py)",
    "seed_inspection_demo": (
        "refused: CommandError on an archived tournament (inspection/tests/test_seed_demo.py)"
    ),
    "seed_interviews_demo": (
        "refused: CommandError on an archived tournament (interviews/tests/test_setup_seed.py)"
    ),
    "seed_onboarding_demo": (
        "refused: DEBUG-only command rejects archived demo tournaments before rebuilding them "
        "(core/management/commands/seed_onboarding_demo.py)"
    ),
    "catigoal_replay_export": "allowed: writes a JSON file, no database rows",
    "replay_catigoal": (
        "refused: only creates a new tournament; --reset of an archived replay raises "
        "CommandError (soccer/tests/test_replay_catigoal.py)"
    ),
    "send_due_notifications": (
        "allowed: reads archive state itself: it plans nothing for an archived tournament and "
        "drops its queued mail (core/tests/test_notifications_outbox.py)"
    ),
    "backfill_activity_tags": (
        "allowed: only rewrites tags on log entries, no tournament row changes "
        "(core/tests/test_activity_backfill.py)"
    ),
    "audit_schedule_templates": (
        "refused: --repair skips archived tournaments (reported) unless --force "
        "(soccer/tests/test_audit_schedule_templates_command.py)"
    ),
    "send_test_push": (
        "allowed: sends one test message to a person's own phones, no database rows change "
        "(core/tests/test_push.py)"
    ),
    "generate_regular_notifications": (
        "allowed: reads archive state itself: it skips archived tournaments "
        "(core/tests/test_regular_notifications.py)"
    ),
    "rename_retired_soccer_leagues": (
        "refused: only leagues of non-archived tournaments; the apply step re-checks under "
        "lock_tournament (soccer/tests/test_rename_retired_soccer_leagues.py)"
    ),
    "fetch_enquiry_mail": (
        "allowed: reads archive state itself: it reads no mailbox for an archived tournament "
        "(core/enquiries/tests/test_imap.py)"
    ),
    "prepare_accommodation_rollback": (
        "allowed: a rollback step run with writes paused; it removes the travel proofs of "
        "archived tournaments too (lock_tournament(refuse_archived=False)), as the previous "
        "release cannot manage them (core/tests/test_accommodation_rollback.py)"
    ),
}


@pytest.mark.sweep
def test_every_management_command_has_an_archive_rule():
    ours = {
        name
        for name, app in get_commands().items()
        if app in ("core", "soccer", "rescue", "inspection", "interviews")
    }
    assert ours == set(COMMANDS), "classify the command in COMMANDS"


# -- deliberately not locked (open product decisions, see #213) ----------------------


@pytest.mark.sweep
def test_the_django_admin_and_mail_tracking_are_not_locked(
    admin_client, client, tournament, league
):
    from core.mail.models import OutboundEmail
    from core.tests.factories import OutboundEmailFactory

    team = TeamFactory(league=league)
    emails = {
        route: OutboundEmailFactory(
            tournament=tournament,
            status=OutboundEmail.Status.SENT,
            click_map={"l1": "https://example.test/"},
        )
        for route in ("core:mail_open", "core:mail_click")
    }
    _archive(tournament)
    response = admin_client.post(reverse("admin:core_team_delete", args=[team.pk]), {"post": "yes"})
    assert response.status_code == 302
    assert not Team.objects.filter(pk=team.pk).exists()
    for route, email in emails.items():
        kwargs = {"token": email.tracking_token}
        if route == "core:mail_click":
            kwargs["link_key"] = "l1"
        client.get(reverse(route, kwargs=kwargs))
        email.refresh_from_db()
        assert email.status != OutboundEmail.Status.SENT, route


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores select_for_update.")
class TestRefereeApiArchiveLock:
    """Real row locks: a submission racing an uncommitted archive waits for it, then is refused."""

    @pytest.mark.sweep
    def test_submission_waits_for_an_uncommitted_archive(self, monkeypatch):
        match = MatchFactory()
        tournament = match.stage.league.tournament
        _token, raw, _scorer = mint_scorer_token(match)
        authenticated, real_auth = threading.Event(), api_views.authenticate_capability_token

        def signalling_auth(request, **kwargs):
            token = real_auth(request, **kwargs)
            authenticated.set()
            return token

        monkeypatch.setattr(api_views, "authenticate_capability_token", signalling_auth)
        results = []

        def submit():
            try:
                results.append(_submit_result(Client(), match, raw).status_code)
            finally:
                connection.close()

        with transaction.atomic():
            # What TournamentArchiveView holds until it commits.
            locked = Tournament.objects.select_for_update().get(pk=tournament.pk)
            locked.is_archived = True
            locked.save()
            thread = threading.Thread(target=submit)
            thread.start()
            assert authenticated.wait(timeout=30)
            thread.join(timeout=1)
            assert thread.is_alive()  # past the fast path, blocked on the tournament row
        thread.join(timeout=10)
        assert results == [423]
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED
