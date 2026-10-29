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
from core.roles import Cap
from core.tests.factories import TeamFactory, UserFactory
from core.tests.test_access_matrix import (
    CALLERS,
    TOURNAMENT_ROUTES,
    Outcome,
    build_world,
    expected_outcome,
    new_client,
    observed_outcome,
)
from core.tests.test_archive_lock import Snapshot
from core.views.catigoal_import import CatigoalRefreshView
from rescue.tests.factories import RescueTeamProfileFactory
from soccer.api import views as api_views
from soccer.models import Match
from soccer.tests.catigoal_fixtures import fake_fetch
from soccer.tests.factories import MatchFactory
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.helpers import assert_access, make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


@pytest.fixture
def portal(league):
    """A rescue team-portal profile: its token is the role check for portal writes."""
    return RescueTeamProfileFactory(team=TeamFactory(league=league))


def _archive(tournament):
    tournament.is_archived = True
    tournament.save()


# Every route x method x caller is swept in core/tests/test_archive_lock.py; these pin
# single behaviours by hand.


def test_lock_runs_after_the_role_check(client_for, tournament, match):
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert_access(client_for, url, method="post", anon=404, viewer=403, scorer=403, host=423)


def test_unsupported_method_is_still_405(client_for, tournament, stage):
    # Nothing could be written, so the lock must not mask Django's method check.
    _archive(tournament)
    url = reverse(
        "soccer:stage_progress", kwargs={"slug": tournament.slug, "abbrev": "IR", "pk": stage.pk}
    )
    assert client_for("host").post(url).status_code == 405


def test_portal_lock_links_back_to_the_portal(client, tournament, portal):
    _archive(tournament)
    kwargs = {"slug": tournament.slug, "team_pk": portal.team_id, "token": portal.access_token}
    response = client.post(reverse("rescue:team_document", kwargs=kwargs))
    assert response.status_code == 423
    # The portal home of a soccer team (the fixture's league) is the neutral materials path.
    assert reverse("materials:team_portal_home", kwargs=kwargs).encode() in response.content


def test_reads_still_work_when_archived(host_client, tournament, league):
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert host_client.get(url).status_code == 200


def test_archived_write_changes_nothing(host_client, tournament, league):
    _archive(tournament)
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    contacts = {"contacts-TOTAL_FORMS": "0", "contacts-INITIAL_FORMS": "0"}
    response = host_client.post(url, {"name": "Late Entry", "country": "SK", **contacts})
    assert response.status_code == 423
    assert b"read-only" in response.content
    assert not league.teams.filter(name="Late Entry").exists()


def test_live_write_goes_through(host_client, tournament, league):
    url = reverse("tournament:team_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    # The team form saves its contact formset (#359), here with no contacts.
    contacts = {"contacts-TOTAL_FORMS": "0", "contacts-INITIAL_FORMS": "0"}
    response = host_client.post(url, {"name": "On Time", "country": "SK", **contacts})
    assert response.status_code == 302
    assert league.teams.filter(name="On Time").exists()


def test_json_callers_get_a_json_lock(scorer_client, tournament, match):
    _archive(tournament)
    url = reverse("soccer:match_result_json", kwargs={"slug": tournament.slug, "code": match.code})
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


def test_jump_to_match_still_works_when_archived(scorer_client, tournament, match):
    _archive(tournament)
    url = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})
    response = scorer_client.post(url, {"code": match.code})
    assert response.status_code == 302
    assert response.url == reverse(
        "soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code}
    )


class TestArchiveAction:
    def _url(self, tournament):
        return reverse("tournament:archive", kwargs={"slug": tournament.slug})

    def test_host_only(self, client_for, tournament):
        url = self._url(tournament)
        assert_access(client_for, url, anon=404, viewer=403, scorer=403, host=200, region_admin=200)
        assert_access(client_for, url, method="post", data={"archive": "1"}, scorer=403)
        tournament.refresh_from_db()
        assert tournament.is_archived is False

    def test_confirm_page_offers_the_right_direction(self, host_client, tournament):
        assert b'name="archive" value="1"' in host_client.get(self._url(tournament)).content
        _archive(tournament)
        body = host_client.get(self._url(tournament)).content
        assert b"Unarchive " in body
        assert b'name="archive" value="0"' in body

    def test_archive_then_unarchive_is_audit_logged(self, host_client, host, tournament):
        response = host_client.post(self._url(tournament), {"archive": "1"})
        assert response.url == reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        tournament.refresh_from_db()
        assert tournament.is_archived is True
        assert tournament.archived_at is not None

        host_client.post(self._url(tournament), {"archive": "0"})
        tournament.refresh_from_db()
        assert (tournament.is_archived, tournament.archived_at) == (False, None)

        entries = LogEntry.objects.get_for_object(tournament).filter(action=LogEntry.Action.UPDATE)
        toggles = [e.changes_dict["is_archived"] for e in entries.order_by("timestamp", "pk")]
        assert toggles == [["False", "True"], ["True", "False"]]
        assert {e.actor for e in entries} == {host}

    def test_stale_submit_does_not_flip_back(self, host_client, tournament):
        _archive(tournament)
        stamp = Tournament.objects.get(pk=tournament.pk).archived_at
        # A second tab still showing "Archive" must not unarchive (or re-stamp) it.
        host_client.post(self._url(tournament), {"archive": "1"})
        tournament.refresh_from_db()
        assert (tournament.is_archived, tournament.archived_at) == (True, stamp)

    def test_missing_direction_is_rejected(self, host_client, tournament):
        _archive(tournament)
        assert host_client.post(self._url(tournament)).status_code == 400
        tournament.refresh_from_db()
        assert tournament.is_archived is True


class TestBanner:
    def test_archived_pages_carry_a_banner(self, host_client, tournament, league):
        _archive(tournament)
        for url in (
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug}),
            reverse("tournament:team_list", kwargs={"slug": tournament.slug, "abbrev": "IR"}),
        ):
            body = host_client.get(url).content
            assert b'id="archived-banner"' in body, url

    def test_live_pages_have_no_banner(self, host_client, tournament):
        body = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
        assert b'id="archived-banner"' not in body.content

    @pytest.mark.parametrize(("role", "shown"), [("host", True), ("scorer", False)])
    def test_dashboard_links_the_archive_action(self, client_for, tournament, role, shown):
        body = client_for(role).get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        archive_url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
        assert (archive_url.encode() in body.content) is shown

    @pytest.mark.parametrize(("role", "shown"), [("host", True), ("scorer", False)])
    def test_unarchive_link_in_banner_for_hosts_only(
        self, client_for, tournament, league, role, shown
    ):
        _archive(tournament)
        # The team list has no dashboard Archive button, so only the banner can link it.
        url = reverse("tournament:team_list", kwargs={"slug": tournament.slug, "abbrev": "IR"})
        archive_url = reverse("tournament:archive", kwargs={"slug": tournament.slug}).encode()
        body = client_for(role).get(url).content
        assert b'id="archived-banner"' in body
        assert (archive_url in body) is shown


# -- the archive switch is an audited event ----------------------------------------


def _logged_time(value):
    """auditlog writes datetimes as naive UTC text."""
    return datetime.datetime.fromisoformat(value).replace(tzinfo=datetime.UTC)


def _toggle_entries(tournament):
    return LogEntry.objects.get_for_object(tournament).filter(action=LogEntry.Action.UPDATE)


class TestArchiveAuditLog:
    def _url(self, tournament):
        return reverse("tournament:archive", kwargs={"slug": tournament.slug})

    @pytest.mark.parametrize("kind", ["host", "region_admin", "superuser"])
    def test_each_toggle_is_one_entry_with_actor_and_timestamps(self, client, tournament, kind):
        actor = make_caller(kind, tournament)
        client.force_login(actor)
        before = LogEntry.objects.count()

        client.post(self._url(tournament), {"archive": "1"})
        tournament.refresh_from_db()
        stamp = tournament.archived_at
        assert stamp is not None
        client.post(self._url(tournament), {"archive": "0"})

        # Exactly the two toggles: nothing else is logged on the way.
        assert LogEntry.objects.count() == before + 2
        archived, unarchived = _toggle_entries(tournament).order_by("timestamp", "pk")
        for entry in (archived, unarchived):
            assert entry.actor == actor
            assert entry.content_type == ContentType.objects.get_for_model(Tournament)
            assert entry.object_pk == str(tournament.pk)
            assert set(entry.changes_dict) == {"is_archived", "archived_at"}
        assert archived.changes_dict["is_archived"] == ["False", "True"]
        assert unarchived.changes_dict["is_archived"] == ["True", "False"]
        old, new = archived.changes_dict["archived_at"]
        assert old == "None"
        assert _logged_time(new) == stamp
        assert unarchived.changes_dict["archived_at"][1] == "None"
        assert _logged_time(unarchived.changes_dict["archived_at"][0]) == stamp

    @pytest.mark.parametrize("target", ["1", "0"])
    def test_a_stale_tab_neither_restamps_nor_logs(self, host_client, tournament, target):
        if target == "1":
            _archive(tournament)
        stamp = Tournament.objects.get(pk=tournament.pk).archived_at
        before = LogEntry.objects.count()
        # The second tab still shows the old button and posts the state already in place.
        response = host_client.post(self._url(tournament), {"archive": target})
        assert response.status_code == 302
        tournament.refresh_from_db()
        assert (tournament.is_archived, tournament.archived_at) == (target == "1", stamp)
        assert LogEntry.objects.count() == before

    @pytest.mark.parametrize("archived", [False, True], ids=["archive", "unarchive"])
    @pytest.mark.parametrize("kind", list(CALLERS))
    def test_only_settings_holders_toggle(self, kind, archived, settings, tmp_path):
        settings.MEDIA_ROOT = tmp_path
        world = build_world(False)
        tournament = world.tournament
        if archived:
            _archive(tournament)
        route = next(r for r in TOURNAMENT_ROUTES if r.name == "tournament:archive")
        client = new_client(kind, world)
        want = expected_outcome(route, CALLERS[kind], "POST", public=False, sport=None, world=world)
        stamp = Tournament.objects.get(pk=tournament.pk).archived_at
        before = LogEntry.objects.count()

        response = client.post(self._url(tournament), {"archive": "0" if archived else "1"})

        assert observed_outcome(response) == want
        tournament.refresh_from_db()
        if want is Outcome.ALLOW:
            assert Cap.TOURNAMENT_SETTINGS in CALLERS[kind].caps(None)
            assert tournament.is_archived is not archived
            assert LogEntry.objects.count() == before + 1
        else:
            assert (tournament.is_archived, tournament.archived_at) == (archived, stamp)
            assert LogEntry.objects.count() == before

    def test_the_toggles_show_on_the_activity_page(self, host_client, host, tournament):
        activity = pytest.importorskip(
            "core.activity", reason="the tournament Activity page comes with #344"
        )
        host_client.post(self._url(tournament), {"archive": "1"})
        host_client.post(self._url(tournament), {"archive": "0"})
        entries = activity.tournament_entries(tournament).filter(
            content_type=ContentType.objects.get_for_model(Tournament),
            action=LogEntry.Action.UPDATE,
        )
        assert [e.changes_dict["is_archived"] for e in entries.order_by("timestamp", "pk")] == [
            ["False", "True"],
            ["True", "False"],
        ]
        page = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
        assert page.status_code == 200
        assert page.content.decode().lower().count("is archived") >= 2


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

    @pytest.fixture
    def match(self, stage):
        return MatchFactory(stage=stage)

    @pytest.fixture
    def raw_token(self, match):
        return mint_scorer_token(match)[1]

    def test_a_new_submission_is_refused_and_writes_nothing(
        self, client, tournament, match, raw_token, tmp_path
    ):
        _archive(tournament)
        snapshot = Snapshot(tmp_path)
        response = _submit_result(client, match, raw_token)
        assert response.status_code == 423
        assert response.json() == {"ok": False, "reason": "archived"}
        assert snapshot.changes() == []

    def test_a_replay_of_a_pre_archive_result_answers_as_before(
        self, client, tournament, match, raw_token, tmp_path
    ):
        first = _submit_result(client, match, raw_token)
        assert first.status_code == 200
        _archive(tournament)
        snapshot = Snapshot(tmp_path)
        replay = _submit_result(client, match, raw_token)
        assert (replay.status_code, replay.json()) == (200, first.json())
        assert snapshot.changes() == []
        # A new key is new work, which the archive refuses.
        assert _submit_result(client, match, raw_token, key="k2").status_code == 423

    def test_an_archive_landing_after_auth_still_stops_the_write(
        self, client, tournament, match, raw_token, tmp_path, monkeypatch
    ):
        real_validate = api_views.shadow_validate_match_payload

        def archive_then_validate(m, payload):
            _archive(Tournament.objects.get(pk=tournament.pk))
            return real_validate(m, payload)

        monkeypatch.setattr(api_views, "shadow_validate_match_payload", archive_then_validate)
        snapshot = Snapshot(tmp_path)
        response = _submit_result(client, match, raw_token)
        assert response.status_code == 423
        # Only the archive itself (and its audit entry) landed.
        changed = {line.split(":", 1)[0] for line in snapshot.changes()}
        assert changed == {"core.tournament", "auditlog.logentry"}
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED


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

    def _preview(self, client, region, **extra):
        data = {
            "slug": "RCJE26",
            "region": region,
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "default_country": "",
            "timezone": "",
            **extra,
        }
        assert client.post("/tournaments/import-catigoal/", data).status_code == 200

    def test_the_management_command(self, region_admin, tmp_path):
        _archive(self._cli())
        snapshot = Snapshot(tmp_path)
        with pytest.raises(CommandError, match="archived"):
            self._cli(import_scores=True)
        assert snapshot.changes() == []

    def test_the_web_import_confirm(self, client, region_admin, tmp_path):
        _archive(self._cli())
        self._preview(client, region_admin, import_scores="on")
        snapshot = Snapshot(tmp_path)
        response = client.post("/tournaments/import-catigoal/confirm/")
        assert response.status_code == 302
        assert "archived" in " ".join(str(m) for m in get_messages(response.wsgi_request))
        assert snapshot.changes() == []

    @pytest.mark.parametrize("past_the_mixin", [False, True], ids=["view", "committer"])
    def test_the_refresh_button(self, client, region_admin, tmp_path, monkeypatch, past_the_mixin):
        tournament = self._cli()
        _archive(tournament)
        if past_the_mixin:
            # Without the view's own 423, the committer is the lock.
            monkeypatch.setattr(CatigoalRefreshView, "allow_when_archived", True, raising=False)
        client.force_login(UserFactory(is_superuser=True))
        snapshot = Snapshot(tmp_path)
        response = client.post(
            reverse("tournament:catigoal_refresh", kwargs={"slug": tournament.slug})
        )
        if past_the_mixin:
            assert response.status_code == 302
            assert "archived" in " ".join(str(m) for m in get_messages(response.wsgi_request))
        else:
            assert response.status_code == 423
        assert snapshot.changes() == []


# Every project management command, with what it does to an archived tournament.
COMMANDS = {
    "import_catigoal": "refused: commit_plan raises ImportConflict (TestCatigoal)",
    "import_cms": "refused: CommandError (rescue/tests/test_import_cms.py)",
    "seed_demo": "refused: CommandError (soccer/tests/test_seed_demo_command.py)",
    "seed_onboarding_demo": (
        "refused: DEBUG-only command rejects archived demo tournaments before rebuilding them "
        "(core/management/commands/seed_onboarding_demo.py)"
    ),
    "backfill_robot_photo_thumbnails": (
        "allowed: only adds derived thumbnails, originals untouched (test below)"
    ),
    "catigoal_replay_export": "allowed: writes a JSON file, no database rows",
    "replay_catigoal": (
        "refused: only creates a new tournament; --reset of an archived replay raises "
        "CommandError (soccer/tests/test_replay_catigoal.py)"
    ),
    "strip_robot_photo_metadata": (
        "allowed: sanitises stored originals losslessly, no DB rows change (test below)"
    ),
    "backfill_activity_tags": (
        "allowed: only rewrites tags on log entries, no tournament row changes "
        "(core/tests/test_activity_backfill.py)"
    ),
    "send_due_notifications": (
        "allowed: reads archive state itself: it plans nothing for an archived tournament and "
        "drops its queued mail (core/tests/test_notifications_outbox.py)"
    ),
    "sync_calendar_feeds": (
        "allowed: skips archived tournaments itself and records nothing for them "
        "(core/tests/test_ical_runner.py)"
    ),
    "audit_schedule_templates": (
        "refused: --repair skips archived tournaments (reported) unless --force "
        "(soccer/tests/test_audit_schedule_templates_command.py)"
    ),
    "rename_retired_soccer_leagues": (
        "refused: only leagues of non-archived tournaments; the apply step re-checks under "
        "lock_tournament (soccer/tests/test_rename_retired_soccer_leagues.py)"
    ),
}


def test_every_management_command_has_an_archive_rule():
    ours = {name for name, app in get_commands().items() if app in ("core", "soccer", "rescue")}
    assert ours == set(COMMANDS), "classify the command in COMMANDS"


def test_schedule_template_repair_skips_an_archived_tournament_unless_forced(tournament):
    from soccer.models import ScheduleTemplate

    _archive(tournament)
    ScheduleTemplate.objects.filter(tournament=tournament).delete()
    out = io.StringIO()
    call_command("audit_schedule_templates", repair=True, stdout=out)
    assert not ScheduleTemplate.objects.filter(tournament=tournament).exists()
    assert tournament.slug in out.getvalue()
    call_command("audit_schedule_templates", repair=True, force=True, stdout=io.StringIO())
    assert ScheduleTemplate.objects.filter(tournament=tournament).exists()


def test_thumbnail_backfill_reaches_an_archived_tournament(tournament, settings, tmp_path):
    from soccer.models import RobotPhoto
    from soccer.tests.factories import RobotPhotoFactory

    settings.MEDIA_ROOT = tmp_path
    photo = RobotPhotoFactory(robot__team__league__tournament=tournament)
    _archive(tournament)
    call_command("backfill_robot_photo_thumbnails", stdout=io.StringIO())
    assert RobotPhoto.objects.get(pk=photo.pk).thumbnail


def test_photo_metadata_strip_reaches_an_archived_tournament(tournament, settings, tmp_path):
    from PIL import Image

    from soccer.tests.factories import RobotPhotoFactory

    settings.MEDIA_ROOT = tmp_path
    photo = RobotPhotoFactory(robot__team__league__tournament=tournament)
    with Image.open(photo.image.path) as im:
        im.save(photo.image.path, "PNG", pnginfo=_text_info())
    _archive(tournament)
    out = io.StringIO()
    call_command("strip_robot_photo_metadata", stdout=out)
    assert "Stripped 1" in out.getvalue()
    with Image.open(photo.image.path) as im:
        assert not im.text


def _text_info():
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Comment", "secret")
    return info


# -- deliberately not locked (open product decisions, see #213) ----------------------


def test_django_admin_is_not_locked(admin_client, tournament, league):
    team = TeamFactory(league=league)
    _archive(tournament)
    response = admin_client.post(reverse("admin:core_team_delete", args=[team.pk]), {"post": "yes"})
    assert response.status_code == 302
    assert not Team.objects.filter(pk=team.pk).exists()


@pytest.mark.parametrize("route", ["core:mail_open", "core:mail_click"])
def test_mail_tracking_still_records_on_an_archived_tournament(client, tournament, route):
    from core.mail_models import OutboundEmail
    from core.tests.factories import OutboundEmailFactory

    email = OutboundEmailFactory(
        tournament=tournament,
        status=OutboundEmail.Status.SENT,
        click_map={"l1": "https://example.test/"},
    )
    _archive(tournament)
    kwargs = {"token": email.tracking_token}
    if route == "core:mail_click":
        kwargs["link_key"] = "l1"
    client.get(reverse(route, kwargs=kwargs))
    email.refresh_from_db()
    assert email.status != OutboundEmail.Status.SENT


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores select_for_update.")
class TestRefereeApiArchiveLock:
    """Real row locks: a submission racing an uncommitted archive waits for it, then is refused."""

    def test_submission_waits_for_an_uncommitted_archive(self, monkeypatch):
        match = MatchFactory()
        tournament = match.stage.league.tournament
        _token, raw, _scorer = mint_scorer_token(match)
        authenticated, real_auth = threading.Event(), api_views.authenticate_capability_token

        def signalling_auth(request):
            token = real_auth(request)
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
