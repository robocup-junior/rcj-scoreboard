"""Home, dashboard and tournament create / edit / delete views."""

import datetime
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError
from django.urls import reverse

from core.concurrency import token_for
from core.forms.tournament import TournamentCreateForm, TournamentUpdateForm
from core.models import RegionAdmin, Tournament, TournamentMembership
from core.regions import region_choices
from core.roles import ROLES
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RegionAdminFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.tournament_views_helpers import _update_payload
from soccer.models import ScheduleTemplate
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access, get_home

pytestmark = pytest.mark.django_db

CREATE_URL = "/tournaments/new/"


def _raise_integrity_error(self, commit=True):
    raise IntegrityError("simulated concurrent UNIQUE violation")


def _audit_actors(obj, action):
    return [entry.actor for entry in LogEntry.objects.get_for_object(obj).filter(action=action)]


class TestHomeView:
    def test_anonymous_is_prompted_to_sign_in(self, client):
        assert b"Sign in" in client.get("/").content

    def test_signed_in_user_sees_public_and_own_tournaments(self, client, host, tournament):
        TournamentFactory(is_public=True, name="Public One")
        TournamentFactory(is_public=False, name="Unrelated Private")
        client.force_login(host)
        body = get_home(client).content
        assert tournament.name.encode() in body
        assert b"Public One" in body
        assert b"Unrelated Private" not in body

    @pytest.mark.parametrize(("role", "shown"), [("region_admin", True), ("viewer", False)])
    def test_create_button_only_for_region_admins(self, client_for, role, shown):
        body = client_for(role).get("/").content
        assert (reverse("core:tournament_create").encode() in body) is shown

    def test_non_admin_is_told_tournaments_need_a_request(self, client_for):
        assert b"Organizing a tournament?" in client_for("viewer").get("/").content

    def test_topbar_login_link_returns_to_the_current_page(self, client, public_tournament):
        url = f"/t/{public_tournament.slug}/"
        assert f'/accounts/login/?next={url}"'.encode() in client.get(url).content


FINDER = b"Find your team"
COMMITTEE_KINDS = [
    "host",
    "region_admin",
    "superuser",
    *(key for key, role in ROLES.items() if role.committee),
]
BELOW_COMMITTEE_KINDS = [
    *(key for key, role in ROLES.items() if not role.committee),
    "reviewer_row",
    "referee",
]


class TestScheduleFinder:
    """#384: committee and hosts use the Teams lists; visitors and helpers get the finder."""

    @pytest.fixture(autouse=True)
    def team(self, tournament):
        # A rescue league too, so ``reviewer_row`` gets its reviewer rows.
        LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
        return TeamFactory(league=LeagueFactory(tournament=tournament, abbrev="SC"))

    def test_committee_do_not_see_the_finder(self, client_for, public_tournament):
        for role in COMMITTEE_KINDS:
            response = client_for(role).get(f"/t/{public_tournament.slug}/")
            assert response.status_code == 200, role
            assert FINDER not in response.content, role
            assert not response.context["schedule_teams"], role

    def test_helpers_below_the_committee_see_the_finder(self, client_for, public_tournament):
        for role in BELOW_COMMITTEE_KINDS:
            assert FINDER in client_for(role).get(f"/t/{public_tournament.slug}/").content, role

    def test_volunteer_linked_elsewhere_sees_the_finder(self, client, public_tournament):
        user = UserFactory()
        PersonFactory(tournament=TournamentFactory(), user=user)
        PersonFactory(tournament=public_tournament, user=None)
        client.force_login(user)
        assert FINDER in client.get(f"/t/{public_tournament.slug}/").content

    def test_visitors_see_the_finder(self, client_for, public_tournament, team):
        for role in ("anon", "viewer", "foreign_admin"):
            body = client_for(role).get(f"/t/{public_tournament.slug}/").content
            assert FINDER in body, role
            assert team.name.encode() in body, role

    def test_team_contact_sees_the_finder(self, client, public_tournament, team):
        contact = UserFactory()
        team.contacts.create(email=contact.email, kind="mentor")
        client.force_login(contact)
        assert FINDER in client.get(f"/t/{public_tournament.slug}/").content

    def test_private_tournament_finder_is_for_contacts(self, client, client_for, tournament, team):
        url = f"/t/{tournament.slug}/"
        response = client_for("anon").get(url, {"team": team.pk})
        assert response.status_code == 302
        assert response["Location"] == f"/accounts/login/?next={url}%3Fteam%3D{team.pk}"
        contact = UserFactory()
        team.contacts.create(email=contact.email, kind="mentor")
        client.force_login(contact)
        assert FINDER in client.get(url).content
        assert FINDER not in client_for("host").get(url).content

    @pytest.mark.parametrize("role", ["anon", "host"])
    def test_team_query_still_redirects_to_the_schedule(
        self, client_for, public_tournament, team, role
    ):
        response = client_for(role).get(f"/t/{public_tournament.slug}/", {"team": team.pk})
        assert response["Location"] == reverse(
            "tournament:team_schedule",
            kwargs={
                "slug": public_tournament.slug,
                "abbrev": team.league.abbrev,
                "team_pk": team.pk,
            },
        )


class TestDashboard:
    def test_role_gated_actions(self, client_for, public_tournament):
        slug = public_tournament.slug
        results_url = reverse("soccer:results_entry", kwargs={"slug": slug})
        for role, admin_links, results_cta in (
            ("anon", False, False),
            ("viewer", False, False),
            ("scorer", False, True),
            ("host", True, True),
        ):
            response = client_for(role).get(f"/t/{slug}/")
            assert response.status_code == 200, role
            body = response.content
            assert public_tournament.name.encode() in body, role
            assert (f"/t/{slug}/edit/".encode() in body) is admin_links, role
            # Delete (and Archive) sit on the settings page, away from the dashboard.
            assert f"/t/{slug}/delete/".encode() not in body, role
            # Schedule settings live on the soccer schedule page, not the dashboard.
            assert f"/t/{slug}/schedule/edit/".encode() not in body, role
            assert (results_url.encode() in body) is results_cta, role

    def test_archived_tooltip_uses_tournament_timezone(self, host_client, tournament):
        tournament.timezone = "Asia/Tokyo"
        tournament.is_archived = True
        tournament.save()
        # 23:30 UTC on the 27th is already the 28th in Tokyo.
        stamp = datetime.datetime(2026, 6, 27, 23, 30, tzinfo=datetime.UTC)
        with unlogged_writes("test data: an archived tournament"):
            Tournament.objects.filter(pk=tournament.pk).update(archived_at=stamp)
        body = host_client.get(f"/t/{tournament.slug}/").content
        assert b'title="Archived 28 Jun 2026"' in body

    @pytest.mark.parametrize("known", [True, False])
    def test_jump_to_match(self, scorer_client, public_tournament, stage, known):
        slug = public_tournament.slug
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=stage.league),
            away_team=TeamFactory(league=stage.league),
        )
        response = scorer_client.post(
            reverse("soccer:dashboard_jump_to_match", kwargs={"slug": slug}),
            {"code": match.code if known else "NOPE#1:01"},
        )
        if known:
            expected = reverse("soccer:match_edit", kwargs={"slug": slug, "number": match.number})
        else:
            expected = reverse("soccer:results_entry", kwargs={"slug": slug})
        assert response["Location"] == expected


def _create_payload(home_region, **overrides):
    return {
        "name": "My Tournament",
        "slug": "my-tournament",
        "region": home_region,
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
        assert response["Location"] == "/t/my-tournament/leagues/select/"
        created = Tournament.objects.get(slug="my-tournament")
        assert created.region == tournament.region
        assert TournamentMembership.objects.filter(
            user=region_admin, tournament=created, role="host"
        ).exists()
        assert _audit_actors(created, LogEntry.Action.CREATE) == [region_admin]

    def test_start_from_the_standard_template(self, client, region_admin, tournament):
        client.force_login(region_admin)
        form = client.get(CREATE_URL).context["form"]
        assert form["start_from"].value() == "rcj-standard"
        response = client.post(
            CREATE_URL, _create_payload(tournament.region, start_from="rcj-standard")
        )
        assert response.status_code == 302
        created = Tournament.objects.get(slug="my-tournament")
        assert created.setup_template == "rcj-standard@1"
        assert (created.day_starts_at, created.day_ends_at) == (datetime.time(9), datetime.time(17))
        schedule = created.schedule_template
        assert (schedule.default_match_duration, schedule.referees_per_match) == (
            datetime.timedelta(minutes=40),
            1,
        )
        entries = LogEntry.objects.filter(
            additional_data__tournament_id=created.pk, additional_data__template="rcj-standard@1"
        )
        assert entries.exists()

    def test_hours_typed_on_the_form_beat_the_template(self, client, region_admin, tournament):
        client.force_login(region_admin)
        payload = _create_payload(
            tournament.region, start_from="rcj-standard", day_starts_at="08:00", day_ends_at="12:00"
        )
        client.post(CREATE_URL, payload)
        created = Tournament.objects.get(slug="my-tournament")
        assert (created.day_starts_at, created.day_ends_at) == (datetime.time(8), datetime.time(12))

    def test_no_template_keeps_todays_behaviour(self, client, region_admin, tournament):
        client.force_login(region_admin)
        client.post(CREATE_URL, {**_create_payload(tournament.region), "start_from": ""})
        created = Tournament.objects.get(slug="my-tournament")
        assert created.setup_template == ""
        assert created.day_starts_at is None

    def test_an_unknown_template_is_a_form_error(self, client, region_admin, tournament):
        client.force_login(region_admin)
        response = client.post(CREATE_URL, _create_payload(tournament.region, start_from="nope"))
        assert response.status_code == 400
        assert "start_from" in response.context["form"].errors

    def test_creator_can_add_fields_referees_and_autoplace(self, client, region_admin, tournament):
        # #243: the creator reported a 403 here; the host membership alone must suffice.
        client.force_login(region_admin)
        client.post(CREATE_URL, _create_payload(tournament.region))
        created = Tournament.objects.get(slug="my-tournament")
        RegionAdmin.objects.filter(user=region_admin).delete()
        league = LeagueFactory(tournament=created, abbrev="SIR")
        stage = StageFactory(league=league)
        referee = RefereeFactory(tournament=created)
        kwargs = {"slug": created.slug, "abbrev": league.abbrev}
        urls = [
            reverse("tournament:locations", kwargs={"slug": created.slug}),
            reverse(
                "tournament:person_edit", kwargs={"slug": created.slug, "pk": referee.person_id}
            ),
            reverse("tournament:stage_autoplace_confirm", kwargs={**kwargs, "pk": stage.pk}),
        ]
        for url in urls:
            assert client.get(url).status_code == 200, url

    def test_site_admin_gets_no_host_membership(self, client, tournament):
        admin = UserFactory(is_superuser=True, is_staff=True)
        client.force_login(admin)
        assert client.post(CREATE_URL, _create_payload(tournament.region)).status_code == 302
        assert not TournamentMembership.objects.filter(user=admin).exists()

    @pytest.mark.parametrize("case", ["foreign_region", "invalid_slug", "duplicate_slug"])
    def test_invalid_submission_re_renders(self, client, region_admin, tournament, case):
        overrides = {
            "foreign_region": {"region": "usa"},
            "invalid_slug": {"slug": "Invalid Slug!"},
            "duplicate_slug": {"slug": tournament.slug},
        }[case]
        before = Tournament.objects.count()
        client.force_login(region_admin)
        response = client.post(CREATE_URL, _create_payload(tournament.region, **overrides))
        assert response.status_code == 400
        assert Tournament.objects.count() == before

    def test_slug_race_re_renders_instead_of_500(
        self, client, region_admin, tournament, monkeypatch
    ):
        monkeypatch.setattr(TournamentCreateForm, "save", _raise_integrity_error)
        client.force_login(region_admin)
        response = client.post(CREATE_URL, _create_payload(tournament.region))
        assert response.status_code == 400
        assert b"slug was just created" in response.content
        assert not Tournament.objects.filter(slug="my-tournament").exists()

    def test_region_and_timezone_are_single_choice_picklists(
        self, client, region_admin, tournament
    ):
        client.force_login(region_admin)
        body = client.get(CREATE_URL).content.decode()
        assert '<select name="region"' not in body and '<select name="timezone"' not in body
        assert f'type="radio" name="region" value="{tournament.region}"' in body
        assert 'type="radio" name="timezone" value="Europe/Berlin"' in body
        assert 'name="timezone" value=""' not in body  # required: no "none" row
        client.post(CREATE_URL, _create_payload(tournament.region, timezone="Asia/Tokyo"))
        created = Tournament.objects.get(slug="my-tournament")
        assert (created.region, created.timezone) == (tournament.region, "Asia/Tokyo")

    def test_fresh_form_starts_on_the_default_zone_and_saves_it(
        self, client, region_admin, tournament, settings
    ):
        client.force_login(region_admin)
        body = client.get(CREATE_URL).content.decode()
        checked = re.findall(r'<input[^>]*name="timezone"[^>]*>', body)
        ticked = [t for t in checked if " checked" in t]
        assert len(ticked) == 1 and f'value="{settings.TIME_ZONE}"' in ticked[0]
        payload = _create_payload(tournament.region)
        payload.pop("timezone", None)
        payload["timezone"] = settings.TIME_ZONE
        client.post(CREATE_URL, payload)
        assert Tournament.objects.get(slug="my-tournament").timezone == settings.TIME_ZONE

    @pytest.fixture
    def debian_slim_zones(self, monkeypatch):
        """The zone list without the legacy names, as on Debian without tzdata-legacy."""
        field = TournamentCreateForm.base_fields["timezone"]
        legacy = ("Asia/Calcutta", "America/Buenos_Aires", "US/Eastern")
        monkeypatch.setattr(
            field,
            "choices",
            [(area, [z for z in zones if z[0] not in legacy]) for area, zones in field.choices],
        )

    def test_fresh_form_tells_the_browser_script_the_canonical_zone(
        self, client, region_admin, debian_slim_zones
    ):
        # js/tournament_create.js pre-fills aliases["Asia/Calcutta"] when the list lacks it.
        client.force_login(region_admin)
        aliases = client.get(CREATE_URL).context["form"].timezone_aliases
        assert aliases["Asia/Calcutta"] == "Asia/Kolkata"
        assert aliases["America/Buenos_Aires"] == "America/Argentina/Buenos_Aires"
        assert aliases["US/Eastern"] == "America/New_York"

    def test_legacy_timezone_validates_as_the_canonical_one(
        self, client, region_admin, tournament, debian_slim_zones
    ):
        client.force_login(region_admin)
        payload = _create_payload(tournament.region, timezone="Asia/Calcutta")
        assert client.post(CREATE_URL, payload).status_code == 302
        assert Tournament.objects.get(slug="my-tournament").timezone == "Asia/Kolkata"

    def test_unknown_timezone_is_still_rejected(self, client, region_admin, tournament):
        client.force_login(region_admin)
        payload = _create_payload(tournament.region, timezone="Mars/Olympus")
        assert client.post(CREATE_URL, payload).status_code == 400

    def test_region_picker_carries_timezones_and_keeps_its_order(self, client):
        # js/tournament_create.js regroups the options; without JS the order is unchanged.
        client.force_login(UserFactory(is_superuser=True, is_staff=True))
        response = client.get(CREATE_URL)
        zones = response.context["form"].region_timezones
        assert zones["Europe/Berlin"] == ["germany"]
        assert zones["America/Sao_Paulo"] == ["brazil"]
        body = response.content.decode()
        assert '<select name="region"' not in body
        positions = [
            body.index(f'type="radio" name="region" value="{slug}"')
            for slug, _ in region_choices()
            if slug
        ]
        assert positions == sorted(positions)

    def test_region_timezones_cover_only_the_admins_regions(self, client):
        grant = RegionAdminFactory(region="germany")
        client.force_login(grant.user)
        zones = client.get(CREATE_URL).context["form"].region_timezones
        assert set(map(tuple, zones.values())) == {("germany",)}

    def test_no_region_timezones_without_a_country_region(self, client, region_admin):
        # The fixture tournament is in Global, which has no countries.
        client.force_login(region_admin)
        assert b"region-timezones" not in client.get(CREATE_URL).content

    def test_re_render_keeps_the_chosen_region(self, client):
        grant = RegionAdminFactory(region="germany")
        RegionAdminFactory(user=grant.user, region="brazil")
        client.force_login(grant.user)
        response = client.post(CREATE_URL, _create_payload("brazil", slug="Invalid Slug!"))
        assert response.status_code == 400
        assert re.search(rb'name="region" value="brazil"[^>]*checked', response.content)
        assert b'id="region-timezones"' in response.content

    def test_update_form_has_no_create_hints(self):
        form = TournamentUpdateForm(instance=TournamentFactory())
        assert "data-slugify-from" not in form.fields["slug"].widget.attrs
        assert not hasattr(form, "timezone_aliases")


class TestTournamentUpdateView:
    @pytest.fixture
    def url(self, tournament):
        return f"/t/{tournament.slug}/edit/"

    def test_host_saves_changes_and_update_is_audited(self, host_client, host, tournament, url):
        content = host_client.get(url).content
        assert tournament.name.encode() in content
        # Points live on soccer leagues now, not on the tournament.
        assert b'name="points_win"' not in content
        # The factory's starting role list was logged without an actor; this checks the post.
        before = set(LogEntry.objects.get_for_object(tournament).values_list("pk", flat=True))
        response = host_client.post(
            url, _update_payload(tournament, name="Post-rename", is_public=True)
        )
        assert response["Location"] == f"/t/{tournament.slug}/"
        tournament.refresh_from_db()
        assert (tournament.name, tournament.is_public) == ("Post-rename", True)
        entries = (
            LogEntry.objects.get_for_object(tournament)
            .filter(action=LogEntry.Action.UPDATE)
            .exclude(pk__in=before)
        )
        assert entries.exists() and {entry.actor for entry in entries} == {host}

    def test_host_can_hide_the_join_link_and_stop_volunteer_requests(
        self, host_client, tournament, url
    ):
        accounts = reverse("tournament:join_links", kwargs={"slug": tournament.slug})
        settings = reverse("tournament:join_link_settings", kwargs={"slug": tournament.slug})
        for field, label in (
            ("show_join_link_to_members", b"Show the join links to members"),
            ("accept_volunteer_requests", b"Show volunteer application on tournament page"),
        ):
            assert label not in host_client.get(url).content
            assert label in host_client.get(accounts).content
            tournament.refresh_from_db()
            payload = {**_update_payload(tournament), "token": token_for(tournament)}
            del payload[field]  # an unticked checkbox is not submitted
            assert host_client.post(settings, payload).status_code == 302
            tournament.refresh_from_db()
            assert getattr(tournament, field) is False

    def test_crafted_join_code_is_ignored(self, host_client, tournament, url):
        assert (
            host_client.post(url, _update_payload(tournament, join_code="ABCD2345")).status_code
            == 302
        )
        tournament.refresh_from_db()
        assert not tournament.join_links.exists()

    def test_crafted_region_is_ignored(self, host_client, tournament, url):
        original_region = tournament.region
        payload = _update_payload(tournament, region="usa")
        assert host_client.post(url, payload).status_code == 302
        tournament.refresh_from_db()
        assert tournament.region == original_region

    def test_end_before_start_re_renders(self, host_client, tournament, url):
        payload = _update_payload(tournament, start_date="2026-06-03", end_date="2026-06-01")
        assert host_client.post(url, payload).status_code == 400
        tournament.refresh_from_db()
        assert tournament.start_date.isoformat() != "2026-06-03"

    def test_slug_race_re_renders_instead_of_500(self, host_client, tournament, url, monkeypatch):
        monkeypatch.setattr(TournamentUpdateForm, "save", _raise_integrity_error)
        response = host_client.post(url, _update_payload(tournament, slug="new-slug"))
        assert response.status_code == 400
        assert b"slug already exists" in response.content
        tournament.refresh_from_db()
        assert tournament.slug != "new-slug"


def _schedule_payload(match=40, period=10, half_time=5, **extra):
    return {
        "default_match_duration_minutes": match,
        "default_period_duration_minutes": period,
        "default_half_time_duration_minutes": half_time,
        **extra,
    }


class TestScheduleSettingsView:
    @pytest.fixture
    def url(self, tournament):
        return f"/t/{tournament.slug}/schedule/edit/"

    def test_get_is_seeded_from_the_stored_template(self, host_client, tournament, url):
        template = tournament.schedule_template
        template.default_match_duration = datetime.timedelta(minutes=37)
        template.save()
        assert b'value="37"' in host_client.get(url).content

    def test_host_saves_minutes_as_durations(self, host_client, tournament, url):
        response = host_client.post(url, _schedule_payload(match=34, period=14, half_time=6))
        assert response["Location"] == f"/t/{tournament.slug}/"
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert (
            template.default_match_duration,
            template.default_period_duration,
            template.default_half_time_duration,
            template.autoplace_enabled,  # unchecked box is absent from the POST
        ) == (
            datetime.timedelta(minutes=34),
            datetime.timedelta(minutes=14),
            datetime.timedelta(minutes=6),
            False,
        )

    def test_the_warning_numbers_save_and_short_notice_uses_the_same_rest_threshold(
        self, host_client, tournament, url
    ):
        payload = _schedule_payload(
            rest_threshold_minutes=25, transition_minutes=12, short_notice_minutes=90
        )
        assert host_client.post(url, payload).status_code == 302
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert (
            template.rest_threshold_minutes,
            template.transition_minutes,
            template.short_notice_minutes,
        ) == (25, 12, 25)

    def test_host_switches_the_conflict_rules_per_tournament(self, host_client, tournament, url):
        template = tournament.schedule_template
        assert (
            template.conflict_rule_recorded,
            template.conflict_rule_organization,
            template.conflict_rule_region,
        ) == (True, True, True)
        payload = _schedule_payload(
            conflict_rules_shown="1", conflict_rule_recorded="on", conflict_rule_organization="on"
        )  # a regional event: the same region is no conflict
        assert host_client.post(url, payload).status_code == 302
        template.refresh_from_db()
        assert (
            template.conflict_rule_recorded,
            template.conflict_rule_organization,
            template.conflict_rule_region,
        ) == (True, True, False)

    def test_a_stale_form_without_the_conflict_checkboxes_keeps_the_rules(
        self, host_client, tournament, url
    ):
        template = tournament.schedule_template
        template.conflict_rule_region = False
        template.save()
        assert host_client.post(url, _schedule_payload()).status_code == 302  # no marker
        template.refresh_from_db()
        assert (
            template.conflict_rule_recorded,
            template.conflict_rule_organization,
            template.conflict_rule_region,
        ) == (True, True, False)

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
        assert response.status_code == 400
        assert error_field in response.context["form"].errors
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert template.default_match_duration == datetime.timedelta(minutes=40)
        assert template.default_period_duration == datetime.timedelta(minutes=10)

    def test_untouched_sub_minute_durations_survive_a_save(self, host_client, tournament, url):
        # The form shows whole minutes; a value it did not edit must not be rounded away.
        with unlogged_writes("test data: durations the form cannot write"):
            ScheduleTemplate.objects.filter(tournament=tournament).update(
                default_match_duration=datetime.timedelta(seconds=1050),
                default_period_duration=datetime.timedelta(seconds=525),
                default_half_time_duration=datetime.timedelta(0),
            )
        payload = _schedule_payload(match=18, period=9, half_time=0)
        assert host_client.post(url, payload).status_code == 302
        template = ScheduleTemplate.objects.get(tournament=tournament)
        assert template.default_match_duration == datetime.timedelta(seconds=1050)
        assert template.default_period_duration == datetime.timedelta(seconds=525)

    @pytest.mark.parametrize(("next_value", "back"), [("/back/", True), ("//evil.com/", False)])
    def test_round_trips_to_a_safe_next(self, host_client, tournament, url, next_value, back):
        dashboard = f"/t/{tournament.slug}/"
        page = host_client.get(url, {"next": next_value})
        assert ('name="next" value="/back/"' in page.content.decode()) is back
        assert page.context["cancel_url"] == ("/back/" if back else dashboard)
        response = host_client.post(url, _schedule_payload(next=next_value))
        assert response["Location"] == ("/back/" if back else dashboard)

    def test_slot_equal_to_live_clock_and_zero_half_time_are_valid(self, host_client, url):
        payload = _schedule_payload(match=29, period=12, half_time=5)
        assert host_client.post(url, payload).status_code == 302
        payload = _schedule_payload(match=20, period=10, half_time=0)
        assert host_client.post(url, payload).status_code == 302


class TestTournamentDeleteView:
    @pytest.fixture
    def url(self, tournament):
        return f"/t/{tournament.slug}/delete/"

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

    def test_protected_cascade_redirects_to_settings_with_message(
        self, host_client, tournament, stage, url
    ):
        # Tournament -> League -> Team cascade hits StageEntry.team PROTECT.
        StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
        response = host_client.post(url, {"confirm_slug": tournament.slug}, follow=True)
        assert response.redirect_chain == [(f"/t/{tournament.slug}/edit/", 302)]
        assert Tournament.objects.filter(pk=tournament.pk).exists()
        assert b"cannot be deleted" in response.content

    def test_http_delete_is_405(self, host_client, tournament, url):
        # DeletionMixin.delete would bypass the typed confirmation and the PROTECT guard.
        assert host_client.delete(url).status_code == 405
        assert Tournament.objects.filter(pk=tournament.pk).exists()


def test_dashboard_explains_overdue_for_a_past_event(host_client, tournament):
    """W-19: a tournament whose dates have passed says why its to-dos are overdue."""
    import datetime as dt

    tournament.start_date = dt.date(2026, 3, 12)
    tournament.end_date = dt.date(2026, 3, 14)
    tournament.save()
    LeagueFactory(tournament=tournament)
    html = host_client.get(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "dates are in the past" in html


def test_dashboard_asks_to_archive_an_ended_tournament_until_it_is(host_client, tournament):
    """The daily approval digest goes on until the tournament is archived (F002)."""
    tournament.start_date = datetime.date(2025, 7, 3)
    tournament.end_date = datetime.date(2025, 7, 5)
    tournament.save()
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    html = host_client.get(url).content.decode()
    assert "This tournament ended on 5 July 2025." in html
    assert "Archive it to stop daily approval digests." in html

    tournament.is_archived = True
    tournament.save()
    assert "data-archive-reminder" not in host_client.get(url).content.decode()


# -- one set of settings for create and edit (P-S3) ---------------------------------------------

_SHARED_SETTINGS = [
    "name",
    "slug",
    "start_date",
    "end_date",
    "day_starts_at",
    "day_ends_at",
    "timezone",
    "description",
    "is_public",
    "default_roles",
    "default_roles_for_self_added",
]


def test_create_and_edit_show_the_same_settings_in_the_same_sections(
    client_for, host_client, tournament
):
    create = client_for("region_admin").get(CREATE_URL)
    edit = host_client.get(f"/t/{tournament.slug}/edit/")
    assert create.status_code == edit.status_code == 200
    create_form, edit_form = create.context["form"], edit.context["form"]
    assert all(name in create_form.fields and name in edit_form.fields for name in _SHARED_SETTINGS)
    for name in (
        "show_join_link_to_members",
        "accept_volunteer_requests",
        "volunteers_may_decide_requests",
    ):
        assert name not in create_form.fields and name not in edit_form.fields
    assert [title for title, _ in create_form.sections] == [
        "Basics",
        "Dates and hours",
        "Start from",
        "Setup options",
        "People",
    ]
    assert [title for title, _ in edit_form.sections] == [
        "Basics",
        "Dates and hours",
        "Setup options",
        "People",
    ]
    # Only creation has the region and the "Start from" choices.
    assert {"region", "start_from", "copy_from"} <= set(create_form.fields)
    assert not {"region", "start_from", "copy_from"} & set(edit_form.fields)
    html = create.content.decode()
    for field_name in ("name", "slug", "timezone", "description", "copy_from", "is_public"):
        assert f'name="{field_name}"' in html
    assert 'data-date-range="start"' in html and 'data-date-range="end"' in edit.content.decode()


def test_the_setup_options_show_their_defaults_on_create(client_for):
    form = client_for("region_admin").get(CREATE_URL).context["form"]
    model_defaults = Tournament._meta
    for name in ("is_public", "default_roles_for_self_added"):
        assert form[name].initial == model_defaults.get_field(name).default
    assert form.initial["default_roles"], "the default roles come pre-ticked"
