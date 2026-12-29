"""Home, dashboard and tournament create / edit / delete views."""

import datetime
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.db import IntegrityError
from django.urls import reverse

from core.forms.tournament import TournamentCreateForm, TournamentUpdateForm
from core.models import RegionAdmin, Tournament, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from soccer.models import ScheduleTemplate
from soccer.tests.factories import RefereeFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

CREATE_URL = "/tournaments/new/"


def _raise_integrity_error(self, commit=True):
    raise IntegrityError("simulated concurrent UNIQUE violation")


def _audit_actors(obj, action):
    return [entry.actor for entry in LogEntry.objects.get_for_object(obj).filter(action=action)]


FINDER = b"Find your team"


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
    """Every request to the create page renders a form with all the time zones (0.2 s): the
    checks of the form's validation go through the form, the page is rendered once and posted
    only where a view rule is at stake."""
    assert_access(client_for, CREATE_URL, anon="login", viewer=302)
    assert client_for("viewer").get(CREATE_URL)["Location"] == "/tournaments/request/"
    client.force_login(region_admin)
    region = tournament.region

    def create(slug, **overrides):
        return client.post(CREATE_URL, _create_payload(region, slug=slug, **overrides))

    def form(**overrides):
        return TournamentCreateForm(_create_payload(region, **overrides), user=region_admin)

    # The page: the region and time zone are single-choice pick lists; a fresh form starts on the
    # standard template and the default zone.
    page = client.get(CREATE_URL)
    assert page.status_code == 200
    assert page.context["form"]["start_from"].value() == "rcj-standard"
    body = page.content.decode()
    assert '<select name="region"' not in body and '<select name="timezone"' not in body
    assert f'type="radio" name="region" value="{region}"' in body
    assert 'type="radio" name="timezone" value="Europe/Berlin"' in body
    assert 'name="timezone" value=""' not in body  # required: no "none" row
    ticked = [t for t in re.findall(r'<input[^>]*name="timezone"[^>]*>', body) if " checked" in t]
    assert len(ticked) == 1 and f'value="{settings.TIME_ZONE}"' in ticked[0]
    assert "region-timezones" not in body  # Global has no countries
    assert 'data-date-range="start"' in body

    # The creator becomes host, and the create is audited; no template keeps today's behaviour.
    response = create("t-host", timezone="Asia/Tokyo")
    assert response["Location"] == "/t/t-host/leagues/select/"
    created = Tournament.objects.get(slug="t-host")
    assert (created.region, created.timezone) == (region, "Asia/Tokyo")
    assert created.setup_template == "" and created.day_starts_at is None
    assert TournamentMembership.objects.filter(
        user=region_admin, tournament=created, role="host"
    ).exists()
    assert _audit_actors(created, LogEntry.Action.CREATE) == [region_admin]

    # Start from the standard template.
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

    # Invalid submissions are refused by the form (a slug race re-renders instead of a 500);
    # an unknown template is a form error.
    before = Tournament.objects.count()
    for overrides, bad_field in (
        ({"region": "usa"}, "region"),
        ({"slug": "Invalid Slug!"}, "slug"),
        ({"slug": tournament.slug}, "slug"),
        ({"timezone": "Mars/Olympus"}, "timezone"),
        ({"start_from": "nope"}, "start_from"),
    ):
        bad = form(**{"slug": "t-bad", **overrides})
        assert not bad.is_valid() and bad_field in bad.errors, overrides
    assert Tournament.objects.count() == before
    with monkeypatch.context() as patched:
        patched.setattr(TournamentCreateForm, "save", _raise_integrity_error)
        response = create("t-race")
    assert response.status_code == 400
    assert b"slug was just created" in response.content
    assert not Tournament.objects.filter(slug="t-race").exists()

    # The browser script gets the canonical zone of a legacy name, which validates as that zone;
    # the hours typed on the form beat the template's.
    with monkeypatch.context() as patched:
        field = TournamentCreateForm.base_fields["timezone"]
        legacy = ("Asia/Calcutta", "America/Buenos_Aires", "US/Eastern")
        patched.setattr(
            field,
            "choices",
            [(area, [z for z in zones if z[0] not in legacy]) for area, zones in field.choices],
        )
        aliases = TournamentCreateForm(user=region_admin).timezone_aliases
        assert aliases["Asia/Calcutta"] == "Asia/Kolkata"
        assert aliases["America/Buenos_Aires"] == "America/Argentina/Buenos_Aires"
        assert aliases["US/Eastern"] == "America/New_York"
        response = create(
            "t-legacy",
            timezone="Asia/Calcutta",
            start_from="rcj-standard",
            day_starts_at="08:00",
            day_ends_at="12:00",
        )
        assert response.status_code == 302
        created = Tournament.objects.get(slug="t-legacy")
        assert created.timezone == "Asia/Kolkata"
        assert (created.day_starts_at, created.day_ends_at) == (datetime.time(8), datetime.time(12))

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
    response = host_client.post(url, {"confirm_slug": "wrong"})
    assert response.status_code == 200
    assert Tournament.objects.filter(pk=tournament.pk).exists()
    assert tournament.slug.encode() in response.content
    assert b'aria-invalid="true"' in response.content
    assert b'aria-describedby="delete_error"' in response.content
    # Tournament -> League -> Team cascade hits StageEntry.team PROTECT.
    entry = StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    response = host_client.post(url, {"confirm_slug": tournament.slug})
    assert response["Location"] == f"/t/{tournament.slug}/edit/"
    assert Tournament.objects.filter(pk=tournament.pk).exists()
    assert "cannot be deleted" in " ".join(str(m) for m in get_messages(response.wsgi_request))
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


def test_create_and_edit_show_the_same_settings_in_the_same_sections(region_admin, tournament):
    """On the two forms themselves: building one is as far as the page needs to go."""
    create_form = TournamentCreateForm(user=region_admin)
    edit_form = TournamentUpdateForm(instance=tournament)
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
    # The setup options show their defaults on create.
    model_defaults = Tournament._meta
    for name in ("is_public", "default_roles_for_self_added"):
        assert create_form[name].initial == model_defaults.get_field(name).default
    assert create_form.initial["default_roles"], "the default roles come pre-ticked"
