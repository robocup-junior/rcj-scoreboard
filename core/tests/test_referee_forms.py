import datetime
import zoneinfo
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from core.forms.referee import RefereeAvailabilityForm, RefereeForm
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from soccer.models import RefereeAvailability
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**overrides):
    return {"first_name": "Ada", "last_name": "Lovelace", "active": True, **overrides}


def _eligible(referee):
    return set(referee.league_eligibilities.values_list("league_id", flat=True))


@pytest.fixture
def tour():
    return TournamentFactory(timezone="Europe/Bratislava")


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour)


def _local(tour, day, hour, minute=0):
    return datetime.datetime.combine(
        day, datetime.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )


def test_referee_form_pins_tournament_and_scopes_leagues(tour):
    in_league = LeagueFactory(tournament=tour, abbrev="IR")
    other = LeagueFactory()
    form = RefereeForm(data=_data(), tournament=tour)
    pks = set(form.fields["leagues"].queryset.values_list("pk", flat=True))
    assert in_league.pk in pks
    assert other.pk not in pks
    assert form.is_valid(), form.errors
    assert form.save().tournament_id == tour.pk


def test_sync_eligibility_adds_removes_and_is_idempotent(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    assert list(RefereeForm(instance=referee, tournament=tour).fields["leagues"].initial) in (
        [ir.pk, vis.pk],
        [vis.pk, ir.pk],
    )
    form = RefereeForm(data=_data(leagues=[ir.pk, ev3.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    form.sync_eligibility(referee)
    assert _eligible(referee) == {ir.pk, ev3.pk}
    assert referee.league_eligibilities.count() == 2


def test_blank_email_leaves_user_null(tour):
    form = RefereeForm(data=_data(), tournament=tour)
    assert form.is_valid(), form.errors
    assert form.save().user_id is None


def test_new_email_is_stored_on_the_referee_and_creates_no_account(tour):
    users_before = User.objects.count()
    form = RefereeForm(data=_data(email="Ref@Example.com"), tournament=tour)
    assert form.is_valid(), form.errors
    referee = form.save()
    assert referee.login_email == "ref@example.com"
    assert referee.user_id is None
    assert User.objects.count() == users_before


def test_first_login_links_the_referee(tour, client):
    from django.core import mail
    from sesame.utils import get_query_string

    referee = RefereeForm(data=_data(email="Ref@Example.com"), tournament=tour)
    assert referee.is_valid(), referee.errors
    referee = referee.save()
    other = RefereeFactory(tournament=tour)
    client.post("/accounts/login/", {"email": "ref@example.com"})
    assert len(mail.outbox) == 1
    user = User.objects.get(email="ref@example.com")
    referee.refresh_from_db()
    assert referee.user_id is None  # requesting the link proves nothing yet
    challenge = client.session["login_challenge"]
    response = client.get(f"/accounts/login/verify/{get_query_string(user)}&challenge={challenge}")
    assert response.status_code == 302
    referee.refresh_from_db()
    other.refresh_from_db()
    assert referee.user_id == user.pk
    assert other.user_id is None


def test_changing_the_email_before_login_links_the_new_address(tour, client):
    from sesame.utils import get_query_string

    referee = RefereeFactory(tournament=tour, login_email="typo@example.com")
    form = RefereeForm(data=_data(email="right@example.com"), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors
    form.save()
    assert RefereeForm(tournament=tour, instance=referee).fields["email"].initial == (
        "right@example.com"
    )
    client.post("/accounts/login/", {"email": "typo@example.com"})
    typo = User.objects.get(email="typo@example.com")
    client.get(
        f"/accounts/login/verify/{get_query_string(typo)}"
        f"&challenge={client.session['login_challenge']}"
    )
    referee.refresh_from_db()
    assert referee.user_id is None
    client.post("/accounts/logout/")
    client.post("/accounts/login/", {"email": "right@example.com"})
    right = User.objects.get(email="right@example.com")
    client.get(
        f"/accounts/login/verify/{get_query_string(right)}"
        f"&challenge={client.session['login_challenge']}"
    )
    referee.refresh_from_db()
    assert referee.user_id == right.pk


def test_login_does_not_link_a_second_referee_of_the_same_tournament(tour):
    from soccer.referee_link import link_referees

    user = UserFactory(email="ref@example.com")
    first = RefereeFactory(tournament=tour, user=user)
    second = RefereeFactory(tournament=tour, login_email="REF@example.com")
    assert link_referees(user) == 0
    second.refresh_from_db()
    assert second.user_id is None
    first.refresh_from_db()
    assert first.user_id == user.pk


def test_an_already_linked_referee_stays_linked_when_the_form_is_saved_unchanged(tour):
    user = UserFactory(email="ref@example.com")
    referee = RefereeFactory(tournament=tour, user=user)
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors
    assert form.save().user_id == user.pk


def test_existing_email_links_without_duplicate_user(tour):
    existing = UserFactory(email="ref@example.com")
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour)
    assert form.is_valid(), form.errors
    assert form.save().user_id == existing.pk
    assert User.objects.filter(email__iexact="ref@example.com").count() == 1


def test_edit_prefills_email_and_clearing_it_unlinks():
    ref = RefereeFactory(user=UserFactory(email="ref@example.com"))
    assert RefereeForm(tournament=ref.tournament, instance=ref).fields["email"].initial == (
        "ref@example.com"
    )
    form = RefereeForm(data=_data(email=""), tournament=ref.tournament, instance=ref)
    assert form.is_valid(), form.errors
    assert form.save().user_id is None


def test_email_already_linked_in_same_tournament_is_rejected(tour):
    RefereeFactory(tournament=tour, user=UserFactory(email="ref@example.com"))
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour)
    assert not form.is_valid()
    assert "email" in form.errors


def test_login_email_shared_in_same_tournament_is_rejected_case_insensitively(tour):
    RefereeFactory(
        tournament=tour, first_name="Grace", last_name="Hopper", login_email="ref@example.com"
    )
    form = RefereeForm(data=_data(email="REF@Example.com"), tournament=tour)
    assert not form.is_valid()
    assert "Grace Hopper" in form.errors["email"][0]


def test_login_email_may_repeat_across_tournaments_and_on_the_same_referee(tour):
    RefereeFactory(tournament=TournamentFactory(), login_email="ref@example.com")
    assert RefereeForm(data=_data(email="ref@example.com"), tournament=tour).is_valid()
    own = RefereeFactory(tournament=tour, login_email="own@example.com")
    assert RefereeForm(
        data=_data(email="own@example.com"), tournament=tour, instance=own
    ).is_valid()


def test_db_rejects_duplicate_login_email_in_a_tournament(tour):
    from django.db import IntegrityError, transaction

    RefereeFactory(tournament=tour, login_email="ref@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tour, login_email="REF@example.com")
    RefereeFactory(tournament=tour, login_email="")
    RefereeFactory(tournament=tour, login_email="")


def test_availability_form_combines_into_aware_instants(tour, referee):
    form = RefereeAvailabilityForm(
        data={"date": tour.start_date.isoformat(), "starts_at": "09:00", "ends_at": "12:00"},
        referee=referee,
    )
    assert form.is_valid(), form.errors
    window = form.save()
    assert window.starts_at == _local(tour, tour.start_date, 9)
    assert window.starts_at.utcoffset() == _local(tour, tour.start_date, 9).utcoffset()


@pytest.mark.parametrize(
    "day_offset, starts_at, ends_at, error",
    [
        (None, "12:00", "12:00", "ends_at"),
        (None, "12:00", "11:00", "ends_at"),
        (5, "09:00", "12:00", "date range"),
    ],
)
def test_availability_form_rejects(tour, referee, day_offset, starts_at, ends_at, error):
    day = (
        tour.start_date
        if day_offset is None
        else tour.end_date + datetime.timedelta(days=day_offset)
    )
    form = RefereeAvailabilityForm(
        data={"date": day.isoformat(), "starts_at": starts_at, "ends_at": ends_at},
        referee=referee,
    )
    assert not form.is_valid()
    if error == "ends_at":
        assert "ends_at" in form.errors
    else:
        assert any(error in " ".join(errs) for errs in form.errors.values())


def test_availability_form_edit_populates_local_fields(tour, referee):
    window = RefereeAvailability.objects.create(
        referee=referee,
        starts_at=_local(tour, tour.start_date, 8),
        ends_at=_local(tour, tour.start_date, 10, 30),
    )
    form = RefereeAvailabilityForm(instance=window, referee=referee)
    assert form.initial["date"] == tour.start_date
    assert form.initial["starts_at"] == datetime.time(8, 0)
    assert form.initial["ends_at"] == datetime.time(10, 30)


def test_availability_form_overnight_window_round_trips(tour, referee):
    next_day = tour.start_date + datetime.timedelta(days=1)
    if next_day > tour.end_date:
        pytest.skip("tournament too short for a multi-day window")
    form = RefereeAvailabilityForm(
        data={
            "date": tour.start_date.isoformat(),
            "starts_at": "22:00",
            "end_date": next_day.isoformat(),
            "ends_at": "02:00",
        },
        referee=referee,
    )
    assert form.is_valid(), form.errors
    window = form.save()
    assert window.ends_at == _local(tour, next_day, 2)
    edit = RefereeAvailabilityForm(instance=window, referee=referee)
    assert edit.initial["date"] == tour.start_date
    assert edit.initial["end_date"] == next_day
    assert edit.initial["ends_at"] == datetime.time(2, 0)


def test_new_referee_offers_optional_whole_event_window(tour):
    form = RefereeForm(tournament=tour)
    assert form.initial["availability_start"] == _local(tour, tour.start_date, 0)
    assert form.initial["availability_end"] == _local(
        tour, tour.end_date + datetime.timedelta(days=1), 0
    )
    assert "position" not in form.fields
    assert "or more counts as experienced" in form.fields["experience_level"].help_text


def test_initial_availability_uses_tournament_local_time(tour):
    form = RefereeForm(
        data=_data(
            add_initial_availability="on",
            availability_start=f"{tour.start_date}T09:00",
            availability_end=f"{tour.start_date}T17:00",
        ),
        tournament=tour,
    )
    assert form.is_valid(), form.errors
    referee = form.save()
    form.save_initial_availability(referee)
    window = referee.availability.get()
    assert window.starts_at == _local(tour, tour.start_date, 9)
    assert window.ends_at == _local(tour, tour.start_date, 17)


@pytest.mark.parametrize("start,end", [("09:00", ""), ("17:00", "09:00")])
def test_initial_window_rejects_missing_or_reversed_times(tour, start, end):
    form = RefereeForm(
        data=_data(
            add_initial_availability="on",
            availability_start=f"{tour.start_date}T{start}" if start else "",
            availability_end=f"{tour.start_date}T{end}" if end else "",
        ),
        tournament=tour,
    )
    assert not form.is_valid()
    assert "availability_end" in form.errors


def test_initial_window_rejects_wholly_outside_event(tour):
    day = tour.start_date - datetime.timedelta(days=5)
    form = RefereeForm(
        data=_data(
            add_initial_availability="on",
            availability_start=f"{day}T09:00",
            availability_end=f"{day}T17:00",
        ),
        tournament=tour,
    )
    assert not form.is_valid()
    assert "availability_start" in form.errors


def test_edit_referee_does_not_offer_initial_window(referee, tour):
    form = RefereeForm(instance=referee, tournament=tour)
    assert "add_initial_availability" not in form.fields


# --- experience level and past events (#382) ------------------------------------------------


@pytest.mark.parametrize("value", ["0", "2.5", "3.0", "5", "5.0"])
def test_experience_level_accepts_decimals_from_0_to_5(tour, value):
    form = RefereeForm(data=_data(experience_level=value), tournament=tour)
    assert form.is_valid(), form.errors


@pytest.mark.parametrize("value", ["5.1", "-1", "2.55", "abc"])
def test_experience_level_rejects_values_outside_the_scale(tour, value):
    form = RefereeForm(data=_data(experience_level=value), tournament=tour)
    assert not form.is_valid()
    assert "experience_level" in form.errors


def test_experience_and_past_events_are_saved_and_optional(tour):
    form = RefereeForm(data=_data(experience_level="2.5", past_events="4"), tournament=tour)
    assert form.is_valid(), form.errors
    saved = form.save()
    saved.refresh_from_db()
    assert (saved.experience_level, saved.past_events) == (Decimal("2.5"), 4)
    blank = RefereeForm(data=_data(first_name="Bo"), tournament=tour)
    assert blank.is_valid(), blank.errors
    assert blank.save().experience_level is None


def test_negative_past_events_are_rejected(tour):
    form = RefereeForm(data=_data(past_events="-1"), tournament=tour)
    assert not form.is_valid()


@pytest.mark.parametrize(
    ("level", "experienced"), [("3.0", True), ("2.9", False), ("5.0", True), (None, False)]
)
def test_three_or_more_counts_as_experienced(level, experienced):
    referee = RefereeFactory.build(experience_level=None if level is None else Decimal(level))
    assert referee.is_experienced is experienced


# --- R32: "can referee" versus "wants to referee" ---------------------------------------------


def _wants(referee):
    return dict(referee.league_eligibilities.values_list("league__abbrev", "wants"))


def test_the_form_saves_can_and_want_per_league(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    form = RefereeForm(
        data=_data(leagues=[ir.pk, vis.pk], wanted_leagues=[vis.pk, ev3.pk]),
        instance=referee,
        tournament=tour,
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    # Wanting EV3 also makes them able to referee it.
    assert _wants(referee) == {"IR": False, "VIS": True, "EV3": True}


def test_editing_changes_wants_without_recreating_rows(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    row = RefereeLeagueEligibilityFactory(referee=referee, league=ir)  # a pre-split row: both
    assert row.wants is True
    form = RefereeForm(data=_data(leagues=[ir.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.sync_eligibility(referee)
    row.refresh_from_db()
    assert row.wants is False


def test_the_form_prefills_wanted_leagues_from_the_wants_flag(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir, wants=True)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis, wants=False)
    form = RefereeForm(instance=referee, tournament=tour)
    assert list(form.fields["wanted_leagues"].initial) == [ir.pk]
    assert set(form.fields["leagues"].initial) == {ir.pk, vis.pk}
