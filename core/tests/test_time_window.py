"""The daily time window on tournaments and leagues: rules, inheritance and the forms."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from core.models import TimeWindow, Tournament
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db

NINE = datetime.time(9)
FIVE_PM = datetime.time(17)
# The league form requires a soccer league's scoring fields.
SOCCER_SCORING = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}


def test_the_window_rules_hold_in_python_and_in_the_database():
    """A tournament and a league alike: both or neither time, the start before the end; the
    league inherits the tournament's window unless it has its own."""
    for factory in (TournamentFactory, LeagueFactory):
        obj = factory(day_starts_at=None, day_ends_at=None)
        for starts_at, ends_at, field in [
            (NINE, None, "day_ends_at"),
            (None, FIVE_PM, "day_starts_at"),
            (FIVE_PM, NINE, "day_ends_at"),
            (NINE, NINE, "day_ends_at"),
        ]:
            obj.day_starts_at, obj.day_ends_at = starts_at, ends_at
            with pytest.raises(ValidationError) as exc:
                obj.full_clean()
            assert field in exc.value.message_dict, (factory, starts_at, ends_at)
            with transaction.atomic(), pytest.raises(IntegrityError):
                type(obj).objects.filter(pk=obj.pk).update(
                    day_starts_at=starts_at, day_ends_at=ends_at
                )
        for starts_at, ends_at in [(None, None), (NINE, FIVE_PM)]:
            obj.day_starts_at, obj.day_ends_at = starts_at, ends_at
            obj.full_clean()

    assert TournamentFactory().time_window() is None
    window = TournamentFactory(day_starts_at=NINE, day_ends_at=FIVE_PM).time_window()
    assert window == TimeWindow(NINE, FIVE_PM)
    assert str(window) == "09:00-17:00"

    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    assert league.time_window() is None
    tournament.day_starts_at, tournament.day_ends_at = NINE, FIVE_PM
    tournament.save()
    league.refresh_from_db()
    assert league.time_window() == TimeWindow(NINE, FIVE_PM)
    league.day_starts_at, league.day_ends_at = datetime.time(8, 30), datetime.time(12)
    assert league.time_window() == TimeWindow(datetime.time(8, 30), datetime.time(12))


def _create_payload(region, **overrides):
    return {
        "name": "Timed Cup",
        "slug": "timed-cup",
        "region": region,
        "start_date": "2026-06-01",
        "end_date": "2026-06-03",
        "timezone": "Europe/Bratislava",
        "description": "",
        **overrides,
    }


@pytest.mark.sweep
def test_the_tournament_forms_save_validate_and_show_the_window(
    client, host_client, region_admin, tournament
):
    """Create, edit and dashboard through the real forms: a dozen requests."""
    # Create: with a window, without one, and with half of one (refused).
    admin = Client()
    admin.force_login(region_admin)
    create = reverse("core:tournament_create")
    payload = _create_payload(tournament.region, day_starts_at="09:00", day_ends_at="17:30")
    assert admin.post(create, payload).status_code == 302
    created = Tournament.objects.get(slug="timed-cup")
    assert created.time_window() == TimeWindow(NINE, datetime.time(17, 30))
    created.delete()
    assert admin.post(create, _create_payload(tournament.region)).status_code == 302
    assert Tournament.objects.get(slug="timed-cup").time_window() is None
    Tournament.objects.filter(slug="timed-cup").delete()
    response = admin.post(create, _create_payload(tournament.region, day_starts_at="09:00"))
    assert response.status_code == 400
    assert "day_ends_at" in response.context["form"].errors
    assert not Tournament.objects.filter(slug="timed-cup").exists()

    # Edit sets and clears the window; a backwards one is refused.
    url = reverse("tournament:edit", kwargs={"slug": tournament.slug})
    payload = {
        "name": tournament.name,
        "slug": tournament.slug,
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        "timezone": tournament.timezone,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "description": "",
    }
    response = host_client.post(url, {**payload, "day_starts_at": "09:00", "day_ends_at": "17:00"})
    assert response.status_code == 302
    tournament.refresh_from_db()
    assert tournament.time_window() == TimeWindow(NINE, FIVE_PM)
    assert b"09:00" in host_client.get(url).content
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert "09:00-17:00" in host_client.get(dashboard).content.decode()

    response = host_client.post(url, {**payload, "day_starts_at": "17:00", "day_ends_at": "09:00"})
    assert response.status_code == 400
    assert host_client.post(url, payload).status_code == 302
    tournament.refresh_from_db()
    assert tournament.time_window() is None
    assert b"not set" in host_client.get(dashboard).content


@pytest.mark.sweep
def test_the_league_forms_set_an_override_and_show_the_tournament_s_hours(host_client, league):
    tournament = league.tournament
    url = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    # Both forms say both or neither and name the tournament's hours.
    pages = [reverse("tournament:league_create", kwargs={"slug": tournament.slug}), url]
    for page in pages:
        help_text = host_client.get(page).context["form"]["day_starts_at"].help_text
        assert "Set both times" in help_text
        assert "tournament has no hours" in host_client.get(page).content.decode()
    tournament.day_starts_at, tournament.day_ends_at = NINE, FIVE_PM
    tournament.save()
    # The hours are named under the heading and filled into the inputs.
    for page in pages:
        html = host_client.get(page).content.decode()
        assert "(09:00-17:00)" in html
        assert 'value="09:00"' in html and 'value="17:00"' in html

    # The edit sets an override; half of one is refused.
    data = {"name": league.name, "abbrev": league.abbrev, **SOCCER_SCORING}
    response = host_client.post(url, {**data, "day_starts_at": "10:00", "day_ends_at": "16:00"})
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.time_window() == TimeWindow(datetime.time(10), datetime.time(16))
    response = host_client.post(url, {**data, "day_ends_at": "16:00"})
    assert response.status_code == 400
    assert "day_starts_at" in response.context["form"].errors
