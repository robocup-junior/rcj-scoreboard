"""Home, dashboard and tournament create / edit / delete views."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError
from django.urls import reverse

from core.forms.tournament import TournamentCreateForm, TournamentUpdateForm
from core.models import Tournament, TournamentMembership
from core.tests.factories import (
    RegionFactory,
    StageEntryFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import ScheduleTemplate
from soccer.tests.factories import MatchFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

CREATE_URL = "/tournaments/new/"


def _raise_integrity_error(self, commit=True):
    raise IntegrityError("simulated concurrent UNIQUE violation")


def _audit_actors(obj, action):
    return [entry.actor for entry in LogEntry.objects.get_for_object(obj).filter(action=action)]


class TestHomeView:
    def test_anonymous_is_prompted_to_sign_in(self, client):
        assert b"Sign in" in client.get("/").content

    def test_lists_only_visible_tournaments(self, client, host, tournament):
        TournamentFactory(is_public=True, name="Public One")
        TournamentFactory(is_public=False, name="Hidden")
        client.force_login(host)
        body = client.get("/").content
        assert tournament.name.encode() in body
        assert b"Public One" in body
        assert b"Hidden" not in body

    @pytest.mark.parametrize(("role", "shown"), [("region_admin", True), ("viewer", False)])
    def test_create_button_only_for_region_admins(self, client_for, role, shown):
        body = client_for(role).get("/").content
        assert (reverse("core:tournament_create").encode() in body) is shown

    def test_anonymous_gets_the_three_start_choices(self, client):
        body = client.get("/").content.decode()
        for title in ("Join a tournament", "Organize a tournament", "Official duties"):
            assert title in body
        assert "/accounts/login/?next=/tournaments/new/" in body

    def test_anonymous_sees_public_tournaments_only(self, client):
        TournamentFactory(is_public=True, name="Open Cup")
        TournamentFactory(is_public=False, name="Secret Cup")
        body = client.get("/").content
        assert b"Public tournaments" in body
        assert b"Open Cup" in body
        assert b"Secret Cup" not in body

    def test_non_admin_is_told_tournaments_need_a_request(self, client_for):
        assert b"Send your region's admins a request" in client_for("viewer").get("/").content

    def test_topbar_login_link_returns_to_the_current_page(self, client, public_tournament):
        url = f"/t/{public_tournament.slug}/"
        assert f'/accounts/login/?next={url}"'.encode() in client.get(url).content


class TestDashboard:
    def test_private_tournament_is_hidden_from_outsiders(self, client_for, tournament):
        assert_access(client_for, f"/t/{tournament.slug}/", anon=404, viewer=404, host=200)

    def test_unknown_slug_404s(self, client):
        assert client.get("/t/does-not-exist/").status_code == 404

    @pytest.mark.parametrize(
        ("role", "admin_links", "results_cta"),
        [
            ("anon", False, False),
            ("viewer", False, False),
            ("editor", False, True),
            ("host", True, True),
        ],
    )
    def test_role_gated_actions(
        self, client_for, public_tournament, role, admin_links, results_cta
    ):
        slug = public_tournament.slug
        response = client_for(role).get(f"/t/{slug}/")
        assert response.status_code == 200
        body = response.content
        assert public_tournament.name.encode() in body
        assert (f"/t/{slug}/edit/".encode() in body) is admin_links
        assert (f"/t/{slug}/delete/".encode() in body) is admin_links
        assert (f"/t/{slug}/schedule/edit/".encode() in body) is admin_links
        results_url = reverse("soccer:results_entry", kwargs={"slug": slug})
        assert (results_url.encode() in body) is results_cta

    def test_archived_tooltip_uses_tournament_timezone(self, host_client, tournament):
        tournament.timezone = "Asia/Tokyo"
        tournament.is_archived = True
        tournament.save()
        # 23:30 UTC on the 27th is already the 28th in Tokyo.
        stamp = datetime.datetime(2026, 6, 27, 23, 30, tzinfo=datetime.UTC)
        Tournament.objects.filter(pk=tournament.pk).update(archived_at=stamp)
        body = host_client.get(f"/t/{tournament.slug}/").content
        assert b'title="Archived 2026-06-28"' in body

    def test_logout_is_a_post_form(self, client_for, public_tournament):
        # logout is POST-only; a GET link would 405 and leave the user signed in.
        body = client_for("viewer").get(f"/t/{public_tournament.slug}/").content
        assert b'action="/accounts/logout/"' in body
        assert b'method="post"' in body

    @pytest.mark.parametrize("known", [True, False])
    def test_jump_to_match(self, editor_client, public_tournament, stage, known):
        slug = public_tournament.slug
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=stage.league),
            away_team=TeamFactory(league=stage.league),
        )
        response = editor_client.post(
            reverse("soccer:dashboard_jump_to_match", kwargs={"slug": slug}),
            {"code": match.code if known else "NOPE#1:01"},
        )
        if known:
            expected = reverse("soccer:match_edit", kwargs={"slug": slug, "code": match.code})
        else:
            expected = reverse("soccer:results_entry", kwargs={"slug": slug})
        assert response["Location"] == expected


def _create_payload(home_region, **overrides):
    return {
        "name": "My Tournament",
        "slug": "my-tournament",
        "region": home_region.pk,
        "start_date": "2026-06-01",
        "end_date": "2026-06-03",
        "timezone": "Europe/Bratislava",
        "description": "",
        **overrides,
    }


class TestTournamentCreateView:
    def test_access(self, client_for):
        assert_access(client_for, CREATE_URL, anon="login", viewer=302, region_admin=200)
        assert client_for("viewer").get(CREATE_URL)["Location"] == "/tournaments/request/"

    def test_region_admin_becomes_host_and_create_is_audited(
        self, client, region_admin, tournament
    ):
        client.force_login(region_admin)
        response = client.post(CREATE_URL, _create_payload(tournament.region))
        assert response["Location"] == "/t/my-tournament/"
        created = Tournament.objects.get(slug="my-tournament")
        assert created.region == tournament.region
        assert TournamentMembership.objects.filter(
            user=region_admin, tournament=created, role="host"
        ).exists()
        assert _audit_actors(created, LogEntry.Action.CREATE) == [region_admin]

    def test_site_admin_gets_no_host_membership(self, client, tournament):
        admin = UserFactory(is_superuser=True, is_staff=True)
        client.force_login(admin)
        assert client.post(CREATE_URL, _create_payload(tournament.region)).status_code == 302
        assert not TournamentMembership.objects.filter(user=admin).exists()

    @pytest.mark.parametrize("case", ["foreign_region", "invalid_slug", "duplicate_slug"])
    def test_invalid_submission_re_renders(self, client, region_admin, tournament, case):
        overrides = {
            "foreign_region": {"region": RegionFactory().pk},
            "invalid_slug": {"slug": "Invalid Slug!"},
            "duplicate_slug": {"slug": tournament.slug},
        }[case]
        before = Tournament.objects.count()
        client.force_login(region_admin)
        response = client.post(CREATE_URL, _create_payload(tournament.region, **overrides))
        assert response.status_code == 200
        assert Tournament.objects.count() == before

    def test_slug_race_re_renders_instead_of_500(
        self, client, region_admin, tournament, monkeypatch
    ):
        monkeypatch.setattr(TournamentCreateForm, "save", _raise_integrity_error)
        client.force_login(region_admin)
        response = client.post(CREATE_URL, _create_payload(tournament.region))
        assert response.status_code == 200
        assert b"slug was just created" in response.content
        assert not Tournament.objects.filter(slug="my-tournament").exists()


def _update_payload(tournament, **overrides):
    fields = [
        "name",
        "slug",
        "timezone",
        "has_third_place_match",
        "is_public",
        "show_join_link_to_members",
        "accept_volunteer_requests",
        "description",
    ]
    return {
        **{name: getattr(tournament, name) for name in fields},
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        **overrides,
    }


class TestTournamentUpdateView:
    @pytest.fixture
    def url(self, tournament):
        return f"/t/{tournament.slug}/edit/"

    def test_access(self, client_for, url):
        assert_access(client_for, url, anon=404, viewer=404, editor=403, host=200)

    def test_host_saves_changes_and_update_is_audited(self, host_client, host, tournament, url):
        content = host_client.get(url).content
        assert tournament.name.encode() in content
        # Points live on soccer leagues now, not on the tournament.
        assert b'name="points_win"' not in content
        response = host_client.post(
            url, _update_payload(tournament, name="Post-rename", is_public=True)
        )
        assert response["Location"] == f"/t/{tournament.slug}/"
        tournament.refresh_from_db()
        assert (tournament.name, tournament.is_public) == ("Post-rename", True)
        assert _audit_actors(tournament, LogEntry.Action.UPDATE) == [host]

    def test_host_can_hide_the_join_link_from_members(self, host_client, tournament, url):
        assert b"Show the referee join link to members" in host_client.get(url).content
        payload = _update_payload(tournament)
        del payload["show_join_link_to_members"]  # an unticked checkbox is not submitted
        assert host_client.post(url, payload).status_code == 302
        tournament.refresh_from_db()
        assert tournament.show_join_link_to_members is False

    def test_host_can_stop_volunteer_requests(self, host_client, tournament, url):
        assert b"Accept volunteer requests" in host_client.get(url).content
        payload = _update_payload(tournament)
        del payload["accept_volunteer_requests"]  # an unticked checkbox is not submitted
        assert host_client.post(url, payload).status_code == 302
        tournament.refresh_from_db()
        assert tournament.accept_volunteer_requests is False

    def test_crafted_join_code_is_ignored(self, host_client, tournament, url):
        assert (
            host_client.post(url, _update_payload(tournament, join_code="ABCD2345")).status_code
            == 302
        )
        tournament.refresh_from_db()
        assert tournament.join_code is None

    def test_crafted_region_is_ignored(self, host_client, tournament, url):
        original_region = tournament.region
        payload = _update_payload(tournament, region=RegionFactory().pk)
        assert host_client.post(url, payload).status_code == 302
        tournament.refresh_from_db()
        assert tournament.region == original_region

    def test_end_before_start_re_renders(self, host_client, tournament, url):
        payload = _update_payload(tournament, start_date="2026-06-03", end_date="2026-06-01")
        assert host_client.post(url, payload).status_code == 200
        tournament.refresh_from_db()
        assert tournament.start_date.isoformat() != "2026-06-03"

    def test_slug_race_re_renders_instead_of_500(self, host_client, tournament, url, monkeypatch):
        monkeypatch.setattr(TournamentUpdateForm, "save", _raise_integrity_error)
        response = host_client.post(url, _update_payload(tournament, slug="new-slug"))
        assert response.status_code == 200
        assert b"slug already exists" in response.content
        tournament.refresh_from_db()
        assert tournament.slug != "new-slug"


def _schedule_payload(match=25, period=10, half_time=5, brk=5, **extra):
    return {
        "default_match_duration_minutes": match,
        "default_period_duration_minutes": period,
        "default_half_time_duration_minutes": half_time,
        "break_between_matches_minutes": brk,
        **extra,
    }


class TestScheduleSettingsView:
    @pytest.fixture
    def url(self, tournament):
        return f"/t/{tournament.slug}/schedule/edit/"

    def test_access(self, client_for, url):
        assert_access(client_for, url, anon=404, viewer=404, editor=403, host=200)

    def test_get_is_seeded_from_the_stored_template(self, host_client, tournament, url):
        template = tournament.schedule_template
        template.default_match_duration = datetime.timedelta(minutes=37)
        template.save()
        assert b'value="37"' in host_client.get(url).content

    def test_host_saves_minutes_as_durations(self, host_client, tournament, url):
        response = host_client.post(url, _schedule_payload(match=34, period=14, half_time=6, brk=2))
        assert response["Location"] == f"/t/{tournament.slug}/"
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert (
            template.default_match_duration,
            template.default_period_duration,
            template.default_half_time_duration,
            template.break_between_matches,
            template.autoplace_enabled,  # unchecked box is absent from the POST
        ) == (
            datetime.timedelta(minutes=34),
            datetime.timedelta(minutes=14),
            datetime.timedelta(minutes=6),
            datetime.timedelta(minutes=2),
            False,
        )

    @pytest.mark.parametrize(
        ("payload", "error_field"),
        [
            pytest.param(dict(match=25, period=12, half_time=5), "__all__", id="clock"),
            pytest.param(dict(match=0), "default_match_duration_minutes", id="zero-slot"),
            pytest.param(dict(period=0), "default_period_duration_minutes", id="zero-period"),
        ],
    )
    def test_invalid_re_renders_and_persists_nothing(
        self, host_client, tournament, url, payload, error_field
    ):
        response = host_client.post(url, _schedule_payload(**payload))
        assert response.status_code == 200
        assert error_field in response.context["form"].errors
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert template.default_match_duration == datetime.timedelta(minutes=25)
        assert template.default_period_duration == datetime.timedelta(minutes=10)

    def test_untouched_sub_minute_durations_survive_a_save(self, host_client, tournament, url):
        # The form shows whole minutes; a value it did not edit must not be rounded away.
        ScheduleTemplate.objects.filter(tournament=tournament).update(
            default_match_duration=datetime.timedelta(seconds=1050),
            default_period_duration=datetime.timedelta(seconds=525),
            default_half_time_duration=datetime.timedelta(0),
        )
        payload = _schedule_payload(match=18, period=9, half_time=0, brk=7)
        assert host_client.post(url, payload).status_code == 302
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert template.default_match_duration == datetime.timedelta(seconds=1050)
        assert template.default_period_duration == datetime.timedelta(seconds=525)
        assert template.break_between_matches == datetime.timedelta(minutes=7)

    def test_slot_equal_to_live_clock_and_zero_half_time_are_valid(self, host_client, url):
        payload = _schedule_payload(match=29, period=12, half_time=5)
        assert host_client.post(url, payload).status_code == 302
        payload = _schedule_payload(match=20, period=10, half_time=0, brk=0)
        assert host_client.post(url, payload).status_code == 302


class TestTournamentDeleteView:
    @pytest.fixture
    def url(self, tournament):
        return f"/t/{tournament.slug}/delete/"

    def test_access(self, client_for, tournament, url):
        assert_access(client_for, url, anon=404, viewer=404, editor=403, host=200)
        confirm = {"confirm_slug": tournament.slug}
        assert_access(client_for, url, method="post", data=confirm, viewer=404, editor=403)
        assert Tournament.objects.filter(pk=tournament.pk).exists()

    def test_host_deletes_with_typed_slug_and_delete_is_audited(
        self, host_client, host, tournament, url
    ):
        pk = tournament.pk
        response = host_client.post(url, {"confirm_slug": tournament.slug})
        assert response["Location"] == "/"
        assert not Tournament.objects.filter(pk=pk).exists()
        deletes = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Tournament),
            object_pk=str(pk),
            action=LogEntry.Action.DELETE,
        )
        assert [entry.actor for entry in deletes] == [host]

    @pytest.mark.parametrize("typed", ["wrong", ""])
    def test_mismatched_slug_re_renders_with_accessible_error(
        self, host_client, tournament, url, typed
    ):
        response = host_client.post(url, {"confirm_slug": typed})
        assert response.status_code == 200
        assert Tournament.objects.filter(pk=tournament.pk).exists()
        assert tournament.slug.encode() in response.content
        assert b'aria-invalid="true"' in response.content
        assert b'aria-describedby="delete_error"' in response.content

    def test_protected_cascade_redirects_to_dashboard_with_message(
        self, host_client, tournament, stage, url
    ):
        # Tournament -> League -> Team cascade hits StageEntry.team PROTECT.
        StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
        response = host_client.post(url, {"confirm_slug": tournament.slug}, follow=True)
        assert response.redirect_chain == [(f"/t/{tournament.slug}/", 302)]
        assert Tournament.objects.filter(pk=tournament.pk).exists()
        assert b"cannot be deleted" in response.content

    @pytest.mark.parametrize("protected", [False, True])
    def test_http_delete_is_405(self, host_client, tournament, stage, url, protected):
        # DeletionMixin.delete would bypass the typed confirmation and the PROTECT guard.
        if protected:
            StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
        assert host_client.delete(url).status_code == 405
        assert Tournament.objects.filter(pk=tournament.pk).exists()
