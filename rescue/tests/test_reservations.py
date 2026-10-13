"""Regression tests for the Reservation / slot booking slice
(rescue/reservations.py).

Mirrors rescue/tests/test_surveys.py's structure -- host
list-then-settings-editor CRUD, a TeamPortalMixin-based team-facing view
-- but this domain's core correctness property is booking arithmetic
(capacity, one-booking-per-team, deadline gating), not a JSON question
tree, so that's where most of the coverage lives.
"""

from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory
from rescue.portal import get_or_create_team_profile
from rescue.reservations import (
    RescueReservation,
    RescueReservationBooking,
    RescueReservationSlot,
    ReservationError,
    book_slot,
)
from rescue.tests.factories import (
    RescueReservationBookingFactory,
    RescueReservationFactory,
    RescueReservationSlotFactory,
)
from rescue.tests.test_views import _member, _rescue_league

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _list_url(tournament):
    return reverse("rescue:reservation_list", kwargs={"slug": tournament.slug})


def _edit_url(tournament, reservation):
    return reverse(
        "rescue:reservation_edit", kwargs={"slug": tournament.slug, "pk": reservation.pk}
    )


def _slots_url(tournament, reservation):
    return reverse(
        "rescue:reservation_slots", kwargs={"slug": tournament.slug, "pk": reservation.pk}
    )


def _slot_delete_url(tournament, reservation, slot):
    return reverse(
        "rescue:reservation_slot_delete",
        kwargs={"slug": tournament.slug, "pk": reservation.pk, "slot_pk": slot.pk},
    )


def _bookings_url(tournament, reservation):
    return reverse(
        "rescue:reservation_bookings", kwargs={"slug": tournament.slug, "pk": reservation.pk}
    )


def _team_reservation_url(tournament, team, token, reservation):
    return reverse(
        "rescue:team_reservation",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": token,
            "reservation_pk": reservation.pk,
        },
    )


def _portal_home_url(tournament, team, token):
    return reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def _setup(league=None, team=None, reservation_kwargs=None):
    """One tournament, one league, one team with a portal profile, and one
    enabled reservation targeted at that league (unless overridden)."""
    tournament = TournamentFactory(is_public=False)
    league = league or _rescue_league(tournament)
    team = team or TeamFactory(league=league)
    kwargs = {"tournament": tournament, "leagues": [league]}
    kwargs.update(reservation_kwargs or {})
    reservation = RescueReservationFactory(**kwargs)
    profile = get_or_create_team_profile(team)
    return tournament, league, team, reservation, profile


# ---------------------------------------------------------------------------
# RescueReservation.targets_team -- NO "both empty means everyone" fallback
# ---------------------------------------------------------------------------


def test_targets_team_matches_via_league():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    other_league = _rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=other_league)
    reservation = RescueReservationFactory(tournament=tournament, leagues=[league])

    assert reservation.targets_team(team) is True
    assert reservation.targets_team(other_team) is False


def test_targets_team_matches_via_explicit_team():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    other_team = TeamFactory(league=league)
    reservation = RescueReservationFactory(tournament=tournament, teams=[team])

    assert reservation.targets_team(team) is True
    assert reservation.targets_team(other_team) is False


def test_targets_team_both_empty_means_invisible_to_everyone():
    """Deliberate divergence from Survey.targets_team: an untargeted
    reservation targets NO ONE, even though it is enabled -- matches the
    source's literal $or query semantics (see module/class docstrings)."""
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    reservation = RescueReservationFactory(tournament=tournament)

    assert not reservation.leagues.exists()
    assert not reservation.teams.exists()
    assert reservation.targets_team(team) is False


# ---------------------------------------------------------------------------
# book_slot() -- capacity, one-booking-per-team, race-safety plumbing
# ---------------------------------------------------------------------------


def test_book_slot_succeeds_and_records_booking():
    reservation = RescueReservationFactory()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    team = TeamFactory(league=_rescue_league(reservation.tournament))

    booking = book_slot(slot, team)

    assert booking.slot_id == slot.pk
    assert booking.reservation_id == reservation.pk
    assert booking.team_id == team.pk
    assert slot.available_capacity() == 1


def test_book_slot_rejects_once_capacity_full():
    reservation = RescueReservationFactory()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    league = _rescue_league(reservation.tournament)
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)

    book_slot(slot, team_a)
    with pytest.raises(ReservationError, match=r"already booked this slot|another team"):
        book_slot(slot, team_b)

    assert RescueReservationBooking.objects.filter(slot=slot).count() == 1


def test_book_slot_rejects_second_slot_for_same_team_in_same_reservation():
    reservation = RescueReservationFactory()
    slot_a = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    slot_b = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    team = TeamFactory(league=_rescue_league(reservation.tournament))

    book_slot(slot_a, team)
    with pytest.raises(ReservationError, match="already booked a slot"):
        book_slot(slot_b, team)

    assert RescueReservationBooking.objects.filter(reservation=reservation, team=team).count() == 1


def test_book_slot_frees_capacity_after_cancel():
    reservation = RescueReservationFactory()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    league = _rescue_league(reservation.tournament)
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)

    booking = book_slot(slot, team_a)
    booking.delete()

    # A different team can now take the freed spot.
    book_slot(slot, team_b)
    assert RescueReservationBooking.objects.filter(slot=slot).count() == 1


def test_booking_reservation_field_is_denormalized_from_slot():
    booking = RescueReservationBookingFactory()
    assert booking.reservation_id == booking.slot.reservation_id


# ---------------------------------------------------------------------------
# Host: list + create
# ---------------------------------------------------------------------------


def test_host_can_create_reservation_and_lands_in_editor(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_list_url(tournament), {"name": "Interview Slots"})

    assert resp.status_code in (302, 303)
    reservation = RescueReservation.objects.get(tournament=tournament, name="Interview Slots")
    assert resp["Location"] == _edit_url(tournament, reservation)
    assert reservation.enabled is False
    assert reservation.deadline > timezone.now()


def test_editor_role_cannot_create_reservation(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_list_url(tournament))
    assert resp.status_code == 403


def test_host_can_configure_targeting_and_enable(client):
    tournament, league, _team, reservation, _profile = _setup(reservation_kwargs={"leagues": []})
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, reservation),
        {
            "name": "Interview Slots",
            "description": "Bring your robot.",
            "enabled": "on",
            "deadline": "2030-01-01T10:00",
            "leagues": [league.pk],
            "teams": [],
        },
    )
    assert resp.status_code in (302, 303)
    reservation.refresh_from_db()
    assert reservation.enabled is True
    assert reservation.description == "Bring your robot."
    assert list(reservation.leagues.all()) == [league]


def test_reservation_editor_renders_league_and_team_checkboxes(client):
    """Regression: the leagues/teams ModelMultipleChoiceField widget was
    once swapped to CheckboxSelectMultiple() AFTER the queryset setter
    already ran, which silently discarded the populated choices (the
    queryset setter propagates onto whatever widget instance is in
    place at that moment) -- rendering an empty, unusable checkbox list
    with no error anywhere. Assert real <input> elements for each
    league/team actually appear in the GET-rendered HTML, not just that
    a POST with an already-known pk value round-trips."""
    tournament, league, team, reservation, _profile = _setup()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_edit_url(tournament, reservation))
    html = resp.content.decode()
    assert f'value="{league.pk}"' in html
    assert f'value="{team.pk}"' in html


# ---------------------------------------------------------------------------
# Host: slot CRUD
# ---------------------------------------------------------------------------


def test_host_can_add_two_slots_with_different_capacity(client):
    tournament, _league, _team, reservation, _profile = _setup()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp_a = client.post(
        _slots_url(tournament, reservation),
        {"start": "2030-01-01T09:00", "duration_minutes": 15, "capacity": 2},
    )
    resp_b = client.post(
        _slots_url(tournament, reservation),
        {"start": "2030-01-01T09:15", "duration_minutes": 15, "capacity": 1},
    )
    assert resp_a.status_code in (302, 303)
    assert resp_b.status_code in (302, 303)

    slots = list(reservation.slots.order_by("start"))
    assert [s.capacity for s in slots] == [2, 1]
    assert RescueReservationBooking.objects.filter(reservation=reservation).count() == 0


def test_host_can_edit_a_slot_inline(client):
    tournament, _league, _team, reservation, _profile = _setup()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _slots_url(tournament, reservation),
        {
            "slot_pk": slot.pk,
            "start": "2030-02-02T08:00",
            "duration_minutes": 30,
            "capacity": 5,
        },
    )
    assert resp.status_code in (302, 303)
    slot.refresh_from_db()
    assert slot.capacity == 5
    assert slot.duration_minutes == 30


def test_host_can_delete_a_slot(client):
    tournament, _league, _team, reservation, _profile = _setup()
    slot = RescueReservationSlotFactory(reservation=reservation)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_slot_delete_url(tournament, reservation, slot))
    assert resp.status_code in (302, 303)
    assert not RescueReservationSlot.objects.filter(pk=slot.pk).exists()


def test_host_bookings_view_lists_teams_per_slot(client):
    tournament, league, team, reservation, _profile = _setup()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    book_slot(slot, team)
    other_team = TeamFactory(league=league, name="Zzz Team")
    book_slot(slot, other_team)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_bookings_url(tournament, reservation))
    assert resp.status_code == 200
    assert team.name.encode() in resp.content
    assert other_team.name.encode() in resp.content


# ---------------------------------------------------------------------------
# Team portal: visibility / 404s
# ---------------------------------------------------------------------------


def test_team_portal_can_view_slots(client):
    tournament, _league, team, reservation, profile = _setup()
    RescueReservationSlotFactory(reservation=reservation, capacity=2)

    resp = client.get(_team_reservation_url(tournament, team, profile.access_token, reservation))
    assert resp.status_code == 200
    assert reservation.name.encode() in resp.content


def test_wrong_token_gets_404(client):
    tournament, _league, team, reservation, _profile = _setup()

    resp = client.get(_team_reservation_url(tournament, team, "totally-wrong-token", reservation))
    assert resp.status_code == 404


def test_disabled_reservation_gets_404(client):
    tournament, _league, team, reservation, profile = _setup(reservation_kwargs={"enabled": False})

    resp = client.get(_team_reservation_url(tournament, team, profile.access_token, reservation))
    assert resp.status_code == 404


def test_team_not_in_targeted_league_or_team_gets_404(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    other_league = _rescue_league(tournament, abbrev="OTH")
    team = TeamFactory(league=league)
    reservation = RescueReservationFactory(tournament=tournament, leagues=[other_league])
    profile = get_or_create_team_profile(team)

    resp = client.get(_team_reservation_url(tournament, team, profile.access_token, reservation))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Team portal: booking / capacity / cancellation (acceptance scenario)
# ---------------------------------------------------------------------------


def test_team_can_book_an_open_slot(client):
    tournament, _league, team, reservation, profile = _setup()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)

    resp = client.post(
        _team_reservation_url(tournament, team, profile.access_token, reservation),
        {"slot_pk": slot.pk},
        follow=True,
    )
    assert resp.status_code == 200
    booking = RescueReservationBooking.objects.get(reservation=reservation, team=team)
    assert booking.slot_id == slot.pk


def test_second_team_rejected_once_slot_is_full(client):
    tournament, league, team_a, reservation, profile_a = _setup()
    team_b = TeamFactory(league=league)
    profile_b = get_or_create_team_profile(team_b)
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)

    client.post(
        _team_reservation_url(tournament, team_a, profile_a.access_token, reservation),
        {"slot_pk": slot.pk},
    )
    resp = client.post(
        _team_reservation_url(tournament, team_b, profile_b.access_token, reservation),
        {"slot_pk": slot.pk},
    )

    assert resp.status_code == 400
    assert b"another team" in resp.content or b"full" in resp.content.lower()
    assert RescueReservationBooking.objects.filter(slot=slot).count() == 1
    assert not RescueReservationBooking.objects.filter(slot=slot, team=team_b).exists()


def test_team_with_existing_booking_cannot_book_a_second_slot(client):
    tournament, _league, team, reservation, profile = _setup()
    slot_a = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    slot_b = RescueReservationSlotFactory(reservation=reservation, capacity=2)
    url = _team_reservation_url(tournament, team, profile.access_token, reservation)

    client.post(url, {"slot_pk": slot_a.pk})
    resp = client.post(url, {"slot_pk": slot_b.pk})

    assert resp.status_code == 400
    assert RescueReservationBooking.objects.filter(reservation=reservation, team=team).count() == 1
    assert (
        RescueReservationBooking.objects.get(reservation=reservation, team=team).slot_id
        == slot_a.pk
    )


def test_cancelling_frees_the_slot_for_another_team(client):
    tournament, league, team_a, reservation, profile_a = _setup()
    team_b = TeamFactory(league=league)
    profile_b = get_or_create_team_profile(team_b)
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    url_a = _team_reservation_url(tournament, team_a, profile_a.access_token, reservation)
    url_b = _team_reservation_url(tournament, team_b, profile_b.access_token, reservation)

    client.post(url_a, {"slot_pk": slot.pk})
    cancel_resp = client.post(url_a, {"action": "cancel"})
    assert cancel_resp.status_code in (302, 303)
    assert not RescueReservationBooking.objects.filter(slot=slot, team=team_a).exists()

    book_resp = client.post(url_b, {"slot_pk": slot.pk}, follow=True)
    assert book_resp.status_code == 200
    assert RescueReservationBooking.objects.filter(slot=slot, team=team_b).exists()


def test_booking_after_deadline_is_rejected(client):
    tournament, _league, team, reservation, profile = _setup(
        reservation_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)

    resp = client.post(
        _team_reservation_url(tournament, team, profile.access_token, reservation),
        {"slot_pk": slot.pk},
    )
    assert resp.status_code == 403
    assert not RescueReservationBooking.objects.filter(slot=slot, team=team).exists()


def test_cancel_after_deadline_is_rejected(client):
    tournament, _league, team, reservation, profile = _setup()
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    url = _team_reservation_url(tournament, team, profile.access_token, reservation)
    client.post(url, {"slot_pk": slot.pk})

    reservation.deadline = timezone.now() - timedelta(days=1)
    reservation.save(update_fields=["deadline"])

    resp = client.post(url, {"action": "cancel"})
    assert resp.status_code == 403
    assert RescueReservationBooking.objects.filter(slot=slot, team=team).exists()


def test_host_bypasses_deadline_when_visiting_teams_portal_link(client):
    tournament, _league, team, reservation, profile = _setup(
        reservation_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _team_reservation_url(tournament, team, profile.access_token, reservation),
        {"slot_pk": slot.pk},
        follow=True,
    )
    assert resp.status_code == 200
    assert RescueReservationBooking.objects.filter(slot=slot, team=team).exists()


# ---------------------------------------------------------------------------
# Portal card / templatetag
# ---------------------------------------------------------------------------


def test_targeted_reservations_filter_reports_open_state():
    from rescue.templatetags.reservation_tags import targeted_reservations

    _tournament, _league, team, reservation, _profile = _setup()

    cards = targeted_reservations(team)
    assert len(cards) == 1
    assert cards[0]["reservation"] == reservation
    assert cards[0]["state"] == "open"
    assert cards[0]["booked_slot"] is None


def test_targeted_reservations_filter_reports_booked_state_with_slot_time():
    from rescue.templatetags.reservation_tags import targeted_reservations

    _tournament, _league, team, reservation, _profile = _setup()
    slot = RescueReservationSlotFactory(reservation=reservation)
    book_slot(slot, team)

    cards = targeted_reservations(team)
    assert cards[0]["state"] == "booked"
    assert cards[0]["booked_slot"] == slot


def test_targeted_reservations_filter_excludes_untargeted_reservation():
    from rescue.templatetags.reservation_tags import targeted_reservations

    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    RescueReservationFactory(tournament=tournament)  # no leagues/teams set

    assert targeted_reservations(team) == []


def test_targeted_reservations_filter_excludes_disabled_reservation():
    from rescue.templatetags.reservation_tags import targeted_reservations

    _tournament, _league, team, _reservation, _profile = _setup(
        reservation_kwargs={"enabled": False}
    )

    assert targeted_reservations(team) == []


# ---------------------------------------------------------------------------
# Deadlines and slot starts are entered and shown in the tournament timezone
# (RAV-RUN3-R1-F009)
# ---------------------------------------------------------------------------


def _tokyo_setup():
    tournament, league, team, reservation, profile = _setup()
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])
    return tournament, league, team, reservation, profile


def test_reservation_deadline_round_trips_in_tournament_timezone(client):
    tournament, league, _team, reservation, _profile = _tokyo_setup()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _edit_url(tournament, reservation),
        {
            "name": reservation.name,
            "enabled": "on",
            "deadline": "2030-01-01T23:59",
            "leagues": [league.pk],
        },
    )
    assert resp.status_code in (302, 303)
    reservation.refresh_from_db()
    assert reservation.deadline == datetime(2030, 1, 1, 14, 59, tzinfo=UTC)

    body = client.get(_edit_url(tournament, reservation)).content.decode()
    assert 'value="2030-01-01T23:59"' in body
    assert "Time zone: Asia/Tokyo." in body
    body = client.get(_list_url(tournament)).content.decode()
    assert "Deadline (Asia/Tokyo)" in body
    assert "2030-01-01 23:59" in body


def test_slot_start_round_trips_in_tournament_timezone(client):
    tournament, _league, _team, reservation, _profile = _tokyo_setup()
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _slots_url(tournament, reservation),
        {"start": "2030-01-01T09:00", "duration_minutes": 15, "capacity": 1},
    )
    assert resp.status_code in (302, 303)
    slot = reservation.slots.get()
    assert slot.start == datetime(2030, 1, 1, 0, 0, tzinfo=UTC)

    body = client.get(f"{_slots_url(tournament, reservation)}?edit_slot={slot.pk}").content.decode()
    assert 'value="2030-01-01T09:00"' in body
    assert "Time zone: Asia/Tokyo." in body


def test_portal_shows_reservation_times_in_tournament_timezone_with_label(client):
    tournament, _league, team, reservation, profile = _tokyo_setup()
    reservation.deadline = datetime(2099, 1, 1, 14, 59, tzinfo=UTC)
    reservation.save(update_fields=["deadline"])
    slot = RescueReservationSlotFactory(
        reservation=reservation, start=datetime(2099, 1, 2, 0, 0, tzinfo=UTC)
    )

    home = client.get(_portal_home_url(tournament, team, profile.access_token)).content
    assert b"Deadline 2099-01-01 23:59 (Asia/Tokyo)." in home
    page = client.get(
        _team_reservation_url(tournament, team, profile.access_token, reservation)
    ).content
    assert b"Deadline: 2099-01-01 23:59 (Asia/Tokyo)" in page
    assert b"Start (Asia/Tokyo)" in page
    assert b"2099-01-02 09:00" in page

    RescueReservationBookingFactory(slot=slot, team=team)
    home = client.get(_portal_home_url(tournament, team, profile.access_token)).content
    assert b"Booked &middot; 2099-01-02 09:00 Asia/Tokyo" in home
