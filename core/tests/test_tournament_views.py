"""Home, dashboard and tournament create / edit / delete views."""

import datetime
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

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
from tests.helpers import assert_access, get_home, join_settings_token

pytestmark = pytest.mark.django_db

CREATE_URL = "/tournaments/new/"


def _raise_integrity_error(self, commit=True):
    raise IntegrityError("simulated concurrent UNIQUE violation")


def _audit_actors(obj, action):
    return [entry.actor for entry in LogEntry.objects.get_for_object(obj).filter(action=action)]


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


def test_home_and_the_schedule_finder(client, client_for, host, tournament, public_tournament):
    """#384: committee and hosts use the Teams lists; visitors and helpers get the finder."""
    # The home page: signed out prompts to sign in; signed in lists public and own tournaments;
    # only region admins get the create button; others are told tournaments need a request.
    assert b"Sign in" in client.get("/").content
    url = f"/t/{public_tournament.slug}/"
    assert f'/accounts/login/?next={url}"'.encode() in client.get(url).content
    TournamentFactory(is_public=True, name="Public One")
    TournamentFactory(is_public=False, name="Unrelated Private")
    client.force_login(host)
    body = get_home(client).content
    assert tournament.name.encode() in body
    assert b"Public One" in body
    assert b"Unrelated Private" not in body
    create_url = reverse("core:tournament_create").encode()
    for role, shown in (("region_admin", True), ("viewer", False)):
        assert (create_url in client_for(role).get("/").content) is shown, role
    assert b"Organizing a tournament?" in client_for("viewer").get("/").content

    # Committee roles do not see the finder; helpers below the committee do (a sample of each).
    LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")  # for reviewer_row
    team = TeamFactory(league=LeagueFactory(tournament=tournament, abbrev="SC"))
    for role in COMMITTEE_KINDS[:3]:
        response = client_for(role).get(url)
        assert response.status_code == 200, role
        assert FINDER not in response.content, role
        assert not response.context["schedule_teams"], role
    for role in (BELOW_COMMITTEE_KINDS[0], "reviewer_row", "referee"):
        assert FINDER in client_for(role).get(url).content, role
    # A volunteer linked elsewhere, visitors and a team contact see it too.
    user = UserFactory()
    PersonFactory(tournament=TournamentFactory(), user=user)
    PersonFactory(tournament=public_tournament, user=None)
    other = Client()
    other.force_login(user)
    assert FINDER in other.get(url).content
    for role in ("anon", "foreign_admin"):
        body = client_for(role).get(url).content
        assert FINDER in body, role
        assert team.name.encode() in body, role
    contact = UserFactory()
    team.contacts.create(email=contact.email, kind="mentor")
    other = Client()
    other.force_login(contact)
    assert FINDER in other.get(url).content
    # A team query still redirects to the schedule.
    schedule = reverse(
        "tournament:team_schedule",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "team_pk": team.pk},
    )
    for role in ("anon", "host"):
        assert client_for(role).get(url, {"team": team.pk})["Location"] == schedule, role
    # A private tournament's finder is for contacts only.
    tournament.is_public = False
    tournament.save(update_fields=["is_public"])
    response = client_for("anon").get(url, {"team": team.pk})
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={url}%3Fteam%3D{team.pk}"
    assert FINDER in other.get(url).content
    assert FINDER not in client_for("host").get(url).content


def test_the_dashboard(client_for, public_tournament, stage):
    tournament = public_tournament
    scorer_client, host_client = client_for("scorer"), client_for("host")
    slug = tournament.slug
    # Actions are gated by role.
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
        assert tournament.name.encode() in body, role
        assert (f"/t/{slug}/edit/".encode() in body) is admin_links, role
        # Delete (and Archive) sit on the settings page, away from the dashboard.
        assert f"/t/{slug}/delete/".encode() not in body, role
        # Schedule settings live on the soccer schedule page, not the dashboard.
        assert f"/t/{slug}/schedule/edit/".encode() not in body, role
        assert (results_url.encode() in body) is results_cta, role

    # The jump-to-match box goes to the match, or back to results entry for an unknown code.
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league),
        away_team=TeamFactory(league=stage.league),
    )
    jump = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": slug})
    response = scorer_client.post(jump, {"code": match.code})
    assert response["Location"] == reverse(
        "soccer:match_edit", kwargs={"slug": slug, "number": match.number}
    )
    assert scorer_client.post(jump, {"code": "NOPE#1:01"})["Location"] == results_url

    # A tournament whose dates have passed says why its to-dos are overdue (W-19).
    tournament.start_date = datetime.date(2026, 3, 12)
    tournament.end_date = datetime.date(2026, 3, 14)
    tournament.save()
    dashboard = reverse("tournament:dashboard", kwargs={"slug": slug})
    assert "dates are in the past" in host_client.get(dashboard).content.decode()
    # The daily approval digest goes on until the tournament is archived (F002).
    tournament.start_date = datetime.date(2025, 7, 3)
    tournament.end_date = datetime.date(2025, 7, 5)
    tournament.save()
    html = host_client.get(dashboard).content.decode()
    assert "This tournament ended on 5 July 2025." in html
    assert "Archive it to stop daily approval digests." in html
    # The archived tooltip uses the tournament's time zone: 23:30 UTC on the 27th is the 28th in Tokyo.
    tournament.timezone = "Asia/Tokyo"
    tournament.is_archived = True
    tournament.save()
    stamp = datetime.datetime(2026, 6, 27, 23, 30, tzinfo=datetime.UTC)
    with unlogged_writes("test data: an archived tournament"):
        Tournament.objects.filter(pk=tournament.pk).update(archived_at=stamp)
    body = host_client.get(dashboard).content
    assert b'title="Archived 28 Jun 2026"' in body
    assert b"data-archive-reminder" not in body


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


def test_a_region_admin_creates_a_tournament(
    client, client_for, region_admin, tournament, settings, monkeypatch
):
    assert_access(client_for, CREATE_URL, anon="login", viewer=302, region_admin=200)
    assert client_for("viewer").get(CREATE_URL)["Location"] == "/tournaments/request/"
    client.force_login(region_admin)
    region = tournament.region

    def create(slug, **overrides):
        return client.post(CREATE_URL, _create_payload(region, slug=slug, **overrides))

    # The creator becomes host, and the create is audited.
    response = create("t-host")
    assert response["Location"] == "/t/t-host/leagues/select/"
    created = Tournament.objects.get(slug="t-host")
    assert created.region == region
    assert TournamentMembership.objects.filter(
        user=region_admin, tournament=created, role="host"
    ).exists()
    assert _audit_actors(created, LogEntry.Action.CREATE) == [region_admin]

    # Start from the standard template; the hours typed on the form beat it; no template keeps
    # today's behaviour; an unknown template is a form error.
    page = client.get(CREATE_URL)
    assert page.context["form"]["start_from"].value() == "rcj-standard"
    assert create("t-std", start_from="rcj-standard").status_code == 302
    created = Tournament.objects.get(slug="t-std")
    assert created.setup_template == "rcj-standard@1"
    assert (created.day_starts_at, created.day_ends_at) == (datetime.time(9), datetime.time(17))
    schedule = created.schedule_template
    assert (schedule.default_match_duration, schedule.referees_per_match) == (
        datetime.timedelta(minutes=40),
        1,
    )
    assert LogEntry.objects.filter(
        additional_data__tournament_id=created.pk, additional_data__template="rcj-standard@1"
    ).exists()
    create("t-hours", start_from="rcj-standard", day_starts_at="08:00", day_ends_at="12:00")
    created = Tournament.objects.get(slug="t-hours")
    assert (created.day_starts_at, created.day_ends_at) == (datetime.time(8), datetime.time(12))
    create("t-none", start_from="")
    created = Tournament.objects.get(slug="t-none")
    assert created.setup_template == "" and created.day_starts_at is None
    response = create("t-unknown", start_from="nope")
    assert response.status_code == 400
    assert "start_from" in response.context["form"].errors

    # Invalid submissions re-render and create nothing; a slug race re-renders instead of a 500.
    before = Tournament.objects.count()
    for overrides in (
        {"region": "usa"},
        {"slug": "Invalid Slug!"},
        {"slug": tournament.slug},
        {"timezone": "Mars/Olympus"},
    ):
        response = client.post(
            CREATE_URL, _create_payload(region, **{"slug": "t-bad", **overrides})
        )
        assert response.status_code == 400, overrides
    assert Tournament.objects.count() == before
    with monkeypatch.context() as patched:
        patched.setattr(TournamentCreateForm, "save", _raise_integrity_error)
        response = create("t-race")
    assert response.status_code == 400
    assert b"slug was just created" in response.content
    assert not Tournament.objects.filter(slug="t-race").exists()

    # Region and time zone are single-choice pick lists; a fresh form starts on the default zone.
    body = client.get(CREATE_URL).content.decode()
    assert '<select name="region"' not in body and '<select name="timezone"' not in body
    assert f'type="radio" name="region" value="{region}"' in body
    assert 'type="radio" name="timezone" value="Europe/Berlin"' in body
    assert 'name="timezone" value=""' not in body  # required: no "none" row
    ticked = [t for t in re.findall(r'<input[^>]*name="timezone"[^>]*>', body) if " checked" in t]
    assert len(ticked) == 1 and f'value="{settings.TIME_ZONE}"' in ticked[0]
    assert b"region-timezones" not in client.get(CREATE_URL).content  # Global has no countries
    create("t-tokyo", timezone="Asia/Tokyo")
    created = Tournament.objects.get(slug="t-tokyo")
    assert (created.region, created.timezone) == (region, "Asia/Tokyo")

    # The browser script gets the canonical zone of a legacy name, which validates as that zone.
    with monkeypatch.context() as patched:
        field = TournamentCreateForm.base_fields["timezone"]
        legacy = ("Asia/Calcutta", "America/Buenos_Aires", "US/Eastern")
        patched.setattr(
            field,
            "choices",
            [(area, [z for z in zones if z[0] not in legacy]) for area, zones in field.choices],
        )
        aliases = client.get(CREATE_URL).context["form"].timezone_aliases
        assert aliases["Asia/Calcutta"] == "Asia/Kolkata"
        assert aliases["America/Buenos_Aires"] == "America/Argentina/Buenos_Aires"
        assert aliases["US/Eastern"] == "America/New_York"
        assert create("t-legacy", timezone="Asia/Calcutta").status_code == 302
        assert Tournament.objects.get(slug="t-legacy").timezone == "Asia/Kolkata"

    # The creator can add fields, referees and auto-place with the host membership alone (#243).
    created = Tournament.objects.get(slug="t-host")
    RegionAdmin.objects.filter(user=region_admin).delete()
    league = LeagueFactory(tournament=created, abbrev="SIR")
    stage = StageFactory(league=league)
    referee = RefereeFactory(tournament=created)
    kwargs = {"slug": created.slug, "abbrev": league.abbrev}
    urls = [
        reverse("tournament:locations", kwargs={"slug": created.slug}),
        reverse("tournament:person_edit", kwargs={"slug": created.slug, "pk": referee.person_id}),
        reverse("tournament:stage_autoplace_confirm", kwargs={**kwargs, "pk": stage.pk}),
    ]
    for url in urls:
        assert client.get(url).status_code == 200, url


def test_who_else_creates_and_the_region_picker(client, tournament):
    # A site admin gets no host membership.
    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    assert client.post(CREATE_URL, _create_payload(tournament.region)).status_code == 302
    assert not TournamentMembership.objects.filter(user=admin).exists()
    # The region picker carries the time zones and keeps its order (js regroups the options).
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

    # The time zones cover only the admin's regions, and a re-render keeps the chosen region.
    grant = RegionAdminFactory(region="germany")
    client.force_login(grant.user)
    zones = client.get(CREATE_URL).context["form"].region_timezones
    assert set(map(tuple, zones.values())) == {("germany",)}
    RegionAdminFactory(user=grant.user, region="brazil")
    response = client.post(CREATE_URL, _create_payload("brazil", slug="Invalid Slug!"))
    assert response.status_code == 400
    assert re.search(rb'name="region" value="brazil"[^>]*checked', response.content)
    assert b'id="region-timezones"' in response.content
    # The update form has no create hints.
    form = TournamentUpdateForm(instance=TournamentFactory())
    assert "data-slugify-from" not in form.fields["slug"].widget.attrs
    assert not hasattr(form, "timezone_aliases")


def test_the_host_edits_the_tournament_settings(host_client, host, tournament, monkeypatch):
    url = f"/t/{tournament.slug}/edit/"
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

    # The host can hide the join link and stop volunteer requests, on the join links page.
    accounts = reverse("tournament:join_links", kwargs={"slug": tournament.slug})
    settings = reverse("tournament:join_link_settings", kwargs={"slug": tournament.slug})
    for field, label in (
        ("show_join_link_to_members", b"Show the join links to members"),
        ("accept_volunteer_requests", b"Show volunteer application on tournament page"),
    ):
        assert label not in host_client.get(url).content
        assert label in host_client.get(accounts).content
        tournament.refresh_from_db()
        payload = {**_update_payload(tournament), "token": join_settings_token(tournament)}
        del payload[field]  # an unticked checkbox is not submitted
        assert host_client.post(settings, payload).status_code == 302
        tournament.refresh_from_db()
        assert getattr(tournament, field) is False

    # A crafted join code or region is ignored; end before start re-renders.
    assert (
        host_client.post(url, _update_payload(tournament, join_code="ABCD2345")).status_code == 302
    )
    tournament.refresh_from_db()
    assert not tournament.join_links.exists()
    original_region = tournament.region
    assert host_client.post(url, _update_payload(tournament, region="usa")).status_code == 302
    tournament.refresh_from_db()
    assert tournament.region == original_region
    payload = _update_payload(tournament, start_date="2026-06-03", end_date="2026-06-01")
    assert host_client.post(url, payload).status_code == 400
    tournament.refresh_from_db()
    assert tournament.start_date.isoformat() != "2026-06-03"
    # A slug race re-renders instead of a 500.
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


def test_the_schedule_settings_page(host_client, tournament):
    url = f"/t/{tournament.slug}/schedule/edit/"
    template = tournament.schedule_template
    # Invalid input re-renders and persists nothing.
    for payload, error_field in (
        (dict(match=25, period=12, half_time=5), "__all__"),  # the clock does not add up
        (dict(match=0), "default_match_duration_minutes"),
        (dict(period=0), "default_period_duration_minutes"),
    ):
        response = host_client.post(url, _schedule_payload(**payload))
        assert response.status_code == 400
        assert error_field in response.context["form"].errors
        stored = ScheduleTemplate.objects.get(tournament=tournament)
        assert stored.default_match_duration == datetime.timedelta(minutes=40)
        assert stored.default_period_duration == datetime.timedelta(minutes=10)

    # The page is seeded from the stored template; the host saves minutes as durations.
    template.default_match_duration = datetime.timedelta(minutes=37)
    template.save()
    assert b'value="37"' in host_client.get(url).content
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

    # The warning numbers save, and short notice uses the same rest threshold.
    payload = _schedule_payload(
        rest_threshold_minutes=25, transition_minutes=12, short_notice_minutes=90
    )
    assert host_client.post(url, payload).status_code == 302
    template.refresh_from_db()
    assert (
        template.rest_threshold_minutes,
        template.transition_minutes,
        template.short_notice_minutes,
    ) == (25, 12, 25)

    # The host switches the conflict rules per tournament; a stale form without the checkboxes
    # keeps them.
    rules = (
        "conflict_rule_recorded",
        "conflict_rule_organization",
        "conflict_rule_region",
    )
    assert [getattr(template, rule) for rule in rules] == [True, True, True]
    payload = _schedule_payload(
        conflict_rules_shown="1", conflict_rule_recorded="on", conflict_rule_organization="on"
    )
    assert host_client.post(url, payload).status_code == 302  # a regional event
    template.refresh_from_db()
    assert [getattr(template, rule) for rule in rules] == [True, True, False]
    assert host_client.post(url, _schedule_payload()).status_code == 302  # no marker
    template.refresh_from_db()
    assert [getattr(template, rule) for rule in rules] == [True, True, False]

    # Untouched sub-minute durations survive a save: the form shows whole minutes.
    with unlogged_writes("test data: durations the form cannot write"):
        ScheduleTemplate.objects.filter(tournament=tournament).update(
            default_match_duration=datetime.timedelta(seconds=1050),
            default_period_duration=datetime.timedelta(seconds=525),
            default_half_time_duration=datetime.timedelta(0),
        )
    assert (
        host_client.post(url, _schedule_payload(match=18, period=9, half_time=0)).status_code == 302
    )
    template = ScheduleTemplate.objects.get(tournament=tournament)
    assert template.default_match_duration == datetime.timedelta(seconds=1050)
    assert template.default_period_duration == datetime.timedelta(seconds=525)

    # A slot equal to the live clock and a zero half time are valid.
    assert (
        host_client.post(url, _schedule_payload(match=29, period=12, half_time=5)).status_code
        == 302
    )
    assert (
        host_client.post(url, _schedule_payload(match=20, period=10, half_time=0)).status_code
        == 302
    )

    # The page round-trips to a safe next only.
    dashboard = f"/t/{tournament.slug}/"
    for next_value, back in (("/back/", True), ("//evil.com/", False)):
        page = host_client.get(url, {"next": next_value})
        assert ('name="next" value="/back/"' in page.content.decode()) is back
        assert page.context["cancel_url"] == ("/back/" if back else dashboard)
        response = host_client.post(url, _schedule_payload(next=next_value))
        assert response["Location"] == ("/back/" if back else dashboard)


def test_deleting_a_tournament(host_client, host, tournament, stage):
    url = f"/t/{tournament.slug}/delete/"
    # DeletionMixin.delete would bypass the typed confirmation and the PROTECT guard.
    assert host_client.delete(url).status_code == 405
    assert Tournament.objects.filter(pk=tournament.pk).exists()
    # A mismatched slug re-renders with an accessible error.
    for typed in ("wrong", ""):
        response = host_client.post(url, {"confirm_slug": typed})
        assert response.status_code == 200
        assert Tournament.objects.filter(pk=tournament.pk).exists()
        assert tournament.slug.encode() in response.content
        assert b'aria-invalid="true"' in response.content
        assert b'aria-describedby="delete_error"' in response.content
    # Tournament -> League -> Team cascade hits StageEntry.team PROTECT.
    entry = StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    response = host_client.post(url, {"confirm_slug": tournament.slug}, follow=True)
    assert response.redirect_chain == [(f"/t/{tournament.slug}/edit/", 302)]
    assert Tournament.objects.filter(pk=tournament.pk).exists()
    assert b"cannot be deleted" in response.content
    # With the typed slug and nothing protecting it, the host deletes it, and the delete is audited.
    entry.delete()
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
    # The setup options show their defaults on create.
    model_defaults = Tournament._meta
    for name in ("is_public", "default_roles_for_self_added"):
        assert create_form[name].initial == model_defaults.get_field(name).default
    assert create_form.initial["default_roles"], "the default roles come pre-ticked"
