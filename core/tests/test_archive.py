"""Archived tournaments are read-only: every tournament-scoped write answers 423 Locked."""

import datetime
import io

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.urls import reverse

from core.models import RegionAdmin, Team, Tournament
from core.tests.factories import TeamFactory, UserFactory
from core.tests.test_archive_lock import Snapshot
from core.views.catigoal_import import CatigoalRefreshView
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


def test_jump_to_match_still_works_when_archived(scorer_client, tournament, match):
    _archive(tournament)
    url = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})
    response = scorer_client.post(url, {"number": match.number})
    assert response.status_code == 302
    assert response.url == reverse(
        "soccer:match_edit", kwargs={"slug": tournament.slug, "number": match.number}
    )


class TestArchiveAction:
    def _url(self, tournament):
        return reverse("tournament:archive", kwargs={"slug": tournament.slug})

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
