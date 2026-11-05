"""The daily time window on tournaments and leagues: rules, inheritance and the forms."""

import datetime

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.urls import reverse

from core.models import League, TimeWindow, Tournament
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db

NINE = datetime.time(9)
FIVE_PM = datetime.time(17)
# The league form requires a soccer league's scoring fields.
SOCCER_SCORING = {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}


@pytest.fixture(params=["tournament", "league"])
def factory(request):
    return {"tournament": TournamentFactory, "league": LeagueFactory}[request.param]


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "field"),
    [
        (NINE, None, "day_ends_at"),
        (None, FIVE_PM, "day_starts_at"),
        (FIVE_PM, NINE, "day_ends_at"),
        (NINE, NINE, "day_ends_at"),
    ],
)
def test_full_clean_rejects(factory, starts_at, ends_at, field):
    obj = factory(day_starts_at=None, day_ends_at=None)
    obj.day_starts_at, obj.day_ends_at = starts_at, ends_at
    with pytest.raises(ValidationError) as exc:
        obj.full_clean()
    assert field in exc.value.message_dict


@pytest.mark.parametrize(("starts_at", "ends_at"), [(None, None), (NINE, FIVE_PM)])
def test_full_clean_accepts(factory, starts_at, ends_at):
    factory(day_starts_at=starts_at, day_ends_at=ends_at).full_clean()


@pytest.mark.parametrize(
    ("model", "factory_cls"), [(Tournament, TournamentFactory), (League, LeagueFactory)]
)
@pytest.mark.parametrize(
    ("starts_at", "ends_at"), [(NINE, None), (None, FIVE_PM), (FIVE_PM, NINE), (NINE, NINE)]
)
def test_db_rejects_a_half_or_backwards_window(model, factory_cls, starts_at, ends_at):
    obj = factory_cls()
    with pytest.raises(IntegrityError):
        model.objects.filter(pk=obj.pk).update(day_starts_at=starts_at, day_ends_at=ends_at)


def test_tournament_time_window():
    assert TournamentFactory().time_window() is None
    window = TournamentFactory(day_starts_at=NINE, day_ends_at=FIVE_PM).time_window()
    assert window == TimeWindow(NINE, FIVE_PM)
    assert str(window) == "09:00-17:00"


def test_league_window_inherits_the_tournament_s_unless_it_has_its_own():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    assert league.time_window() is None

    tournament.day_starts_at, tournament.day_ends_at = NINE, FIVE_PM
    tournament.save()
    league.refresh_from_db()
    assert league.time_window() == TimeWindow(NINE, FIVE_PM)

    league.day_starts_at, league.day_ends_at = datetime.time(8, 30), datetime.time(12)
    assert league.time_window() == TimeWindow(datetime.time(8, 30), datetime.time(12))


class TestForms:
    def _create_payload(self, region, **overrides):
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

    def test_create_saves_the_window(self, client, region_admin, tournament):
        client.force_login(region_admin)
        payload = self._create_payload(
            tournament.region, day_starts_at="09:00", day_ends_at="17:30"
        )
        assert client.post(reverse("core:tournament_create"), payload).status_code == 302
        created = Tournament.objects.get(slug="timed-cup")
        assert created.time_window() == TimeWindow(NINE, datetime.time(17, 30))

    def test_create_without_a_window_is_fine(self, client, region_admin, tournament):
        client.force_login(region_admin)
        payload = self._create_payload(tournament.region)
        assert client.post(reverse("core:tournament_create"), payload).status_code == 302
        assert Tournament.objects.get(slug="timed-cup").time_window() is None

    def test_create_with_half_a_window_re_renders(self, client, region_admin, tournament):
        client.force_login(region_admin)
        payload = self._create_payload(tournament.region, day_starts_at="09:00")
        response = client.post(reverse("core:tournament_create"), payload)
        assert response.status_code == 400
        assert "day_ends_at" in response.context["form"].errors
        assert not Tournament.objects.filter(slug="timed-cup").exists()

    def test_edit_sets_and_clears_the_window(self, host_client, tournament):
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
        response = host_client.post(
            url, {**payload, "day_starts_at": "09:00", "day_ends_at": "17:00"}
        )
        assert response.status_code == 302
        tournament.refresh_from_db()
        assert tournament.time_window() == TimeWindow(NINE, FIVE_PM)
        assert b"09:00" in host_client.get(url).content

        response = host_client.post(
            url, {**payload, "day_starts_at": "17:00", "day_ends_at": "09:00"}
        )
        assert response.status_code == 400
        assert host_client.post(url, payload).status_code == 302
        tournament.refresh_from_db()
        assert tournament.time_window() is None

    def test_dashboard_shows_the_daily_hours(self, host_client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        assert b"not set" in host_client.get(url).content
        tournament.day_starts_at, tournament.day_ends_at = NINE, FIVE_PM
        tournament.save()
        assert "09:00-17:00" in host_client.get(url).content.decode()

    def test_league_edit_sets_an_override(self, host_client, league):
        url = reverse(
            "tournament:league_edit",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
        )
        data = {"name": league.name, "abbrev": league.abbrev, **SOCCER_SCORING}
        response = host_client.post(url, {**data, "day_starts_at": "10:00", "day_ends_at": "16:00"})
        assert response.status_code == 302
        league.refresh_from_db()
        assert league.time_window() == TimeWindow(datetime.time(10), datetime.time(16))

        response = host_client.post(url, {**data, "day_ends_at": "16:00"})
        assert response.status_code == 400
        assert "day_starts_at" in response.context["form"].errors

    @pytest.mark.parametrize("page", ["league_create", "league_edit"])
    def test_league_form_says_both_or_neither_and_shows_the_tournament_s_hours(
        self, host_client, league, page
    ):
        tournament = league.tournament
        kwargs = {"slug": tournament.slug}
        if page == "league_edit":
            kwargs["abbrev"] = league.abbrev
        url = reverse(f"tournament:{page}", kwargs=kwargs)

        help_text = host_client.get(url).context["form"]["day_starts_at"].help_text
        assert "Set both times" in help_text
        assert "tournament has no daily hours" in host_client.get(url).content.decode()

        tournament.day_starts_at, tournament.day_ends_at = NINE, FIVE_PM
        tournament.save()
        # The hours are named under the heading and filled into the inputs.
        html = host_client.get(url).content.decode()
        assert "(09:00-17:00)" in html
        assert 'value="09:00"' in html and 'value="17:00"' in html
