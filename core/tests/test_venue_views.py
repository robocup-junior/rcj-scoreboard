"""Tests for Venue + VenueAvailability CRUD views (#13)."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import TournamentMembership
from core.nav import append_next
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VenueFactory,
)
from soccer.tests.factories import VenueAvailabilityFactory

pytestmark = pytest.mark.django_db


def _list_url(t, league):
    return reverse(
        "tournament:venue_list",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )


def _detail_url(t, league, venue):
    return reverse(
        "tournament:venue_detail",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def _make_pinned_venue(league, **kwargs):
    """Create a venue and pin it to ``league`` via the M2M — the per-
    league views only see venues whose M2M includes the URL league."""
    venue = VenueFactory(tournament=league.tournament, **kwargs)
    venue.leagues.set([league])
    return venue


# ---------------------------------------------------------------------------
# VenueListView — read visibility
# ---------------------------------------------------------------------------


def test_list_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _make_pinned_venue(league, name="Field 01")
    response = client.get(_list_url(t, league))
    assert response.status_code == 200
    assert b"Field 01" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    _make_pinned_venue(league)
    response = client.get(_list_url(t, league))
    assert response.status_code == 404


def test_list_view_editor_sees_list(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(user)
    response = client.get(_list_url(t, league))
    assert response.status_code == 200


def test_list_view_hides_universal_and_other_league_venues(client):
    """Per Q4/Q3a: the per-league list only shows venues whose M2M
    includes this league. Universal venues (empty M2M) and other-
    league venues are invisible here."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    _make_pinned_venue(ir, name="IR Field")
    VenueFactory(tournament=t, name="Universal")
    _make_pinned_venue(vis, name="VIS Field")
    response = client.get(_list_url(t, ir))
    assert response.status_code == 200
    assert b"IR Field" in response.content
    assert b"Universal" not in response.content
    assert b"VIS Field" not in response.content


# ---------------------------------------------------------------------------
# VenueDetailView — basic render + cross-league tampering
# ---------------------------------------------------------------------------


def test_detail_view_renders_venue(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league, name="Field 07")
    response = client.get(_detail_url(t, league, venue))
    assert response.status_code == 200
    assert b"Field 07" in response.content


def test_detail_view_cross_league_tampering_404s(client):
    """A venue pinned to VIS is invisible under an IR URL."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    venue = _make_pinned_venue(vis)
    response = client.get(_detail_url(t, ir, venue))
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# VenueCreateView
# ---------------------------------------------------------------------------


def _create_url(t, league):
    return reverse(
        "tournament:venue_create",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )


def _host(t):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.HOST)
    return user


def _editor(t):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.EDITOR)
    return user


def test_venue_create_host_happy_path(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 302
    venue = t.venues.get(name="Field 01")
    assert list(venue.leagues.values_list("pk", flat=True)) == [league.pk]


def test_venue_create_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_editor(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 403


def test_venue_create_duplicate_name_surfaces_form_error(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    VenueFactory(tournament=t, name="Field 01")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 200  # re-render with form error
    assert response.context["form"].non_field_errors()


# ---------------------------------------------------------------------------
# VenueUpdateView
# ---------------------------------------------------------------------------


def _edit_url(t, league, venue):
    return reverse(
        "tournament:venue_edit",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def test_venue_update_preserves_admin_set_multi_league(client):
    """Admin-created multi-league venues must survive an edit from
    the per-league UI: the view MUST NOT re-assign venue.leagues on
    edit."""
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    venue = VenueFactory(tournament=t, name="Shared")
    venue.leagues.set([ir, vis])
    client.force_login(_host(t))
    response = client.post(
        _edit_url(t, ir, venue),
        data={"name": "Shared Renamed 2", "short_name": "SR2"},
    )
    assert response.status_code == 302
    venue.refresh_from_db()
    assert venue.name == "Shared Renamed 2"
    assert set(venue.leagues.values_list("pk", flat=True)) == {ir.pk, vis.pk}


# ---------------------------------------------------------------------------
# VenueDeleteView
# ---------------------------------------------------------------------------


def _delete_url(t, league, venue):
    return reverse(
        "tournament:venue_delete",
        kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": venue.pk},
    )


def test_venue_delete_host_happy_path(client):
    from core.models import Venue

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league, name="To Delete")
    client.force_login(_host(t))
    response = client.post(_delete_url(t, league, venue))
    assert response.status_code == 302
    assert not Venue.objects.filter(pk=venue.pk).exists()


def test_venue_delete_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_editor(t))
    response = client.post(_delete_url(t, league, venue))
    assert response.status_code == 403


def test_venue_delete_cascades_availability(client):
    from core.models import Venue
    from soccer.models import VenueAvailability

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    VenueAvailabilityFactory(venue=venue)
    VenueAvailabilityFactory(venue=venue)
    venue_pk = venue.pk
    client.force_login(_host(t))
    response = client.post(_delete_url(t, league, venue))
    assert response.status_code == 302
    assert not Venue.objects.filter(pk=venue_pk).exists()
    assert VenueAvailability.objects.filter(venue_id=venue_pk).count() == 0


# ---------------------------------------------------------------------------
# AvailabilityCreateView
# ---------------------------------------------------------------------------


def _avail_create_url(t, league, venue):
    return reverse(
        "tournament:availability_create",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": venue.pk,
        },
    )


def test_availability_create_host_inside_range_no_warning(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert venue.availability.count() == 1
    msgs = list(get_messages(response.wsgi_request))
    assert all(m.level_tag != "warning" for m in msgs)


def test_availability_create_host_outside_range_emits_warning(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    outside = t.end_date + datetime.timedelta(days=3)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": outside.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert venue.availability.count() == 1
    msgs = list(get_messages(response.wsgi_request))
    warnings = [m for m in msgs if m.level_tag == "warning"]
    assert len(warnings) == 1
    assert "outside the tournament window" in str(warnings[0])


def test_availability_create_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_editor(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# AvailabilityUpdateView
# ---------------------------------------------------------------------------


def _avail_edit_url(t, league, venue, window):
    return reverse(
        "tournament:availability_edit",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": venue.pk,
            "aid": window.pk,
        },
    )


def test_availability_update_host_happy_path(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    window = VenueAvailabilityFactory(venue=venue)
    client.force_login(_host(t))
    response = client.post(
        _avail_edit_url(t, league, venue, window),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "10:00",
            "ends_at": "11:30",
        },
    )
    assert response.status_code == 302
    window.refresh_from_db()
    assert window.starts_at == datetime.time(10, 0)
    assert window.ends_at == datetime.time(11, 30)


def test_availability_update_cross_venue_tampering_404s(client):
    """A window belonging to venue B is invisible under venue A's URL."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue_a = _make_pinned_venue(league, name="A")
    venue_b = _make_pinned_venue(league, name="B")
    window_b = VenueAvailabilityFactory(venue=venue_b)
    client.force_login(_host(t))
    response = client.get(_avail_edit_url(t, league, venue_a, window_b))
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# AvailabilityDeleteView
# ---------------------------------------------------------------------------


def _avail_delete_url(t, league, venue, window):
    return reverse(
        "tournament:availability_delete",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": venue.pk,
            "aid": window.pk,
        },
    )


def test_availability_delete_host_happy_path(client):
    from soccer.models import VenueAvailability

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    window = VenueAvailabilityFactory(venue=venue)
    client.force_login(_host(t))
    response = client.post(_avail_delete_url(t, league, venue, window))
    assert response.status_code == 302
    assert not VenueAvailability.objects.filter(pk=window.pk).exists()


def test_availability_delete_editor_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    window = VenueAvailabilityFactory(venue=venue)
    client.force_login(_editor(t))
    response = client.post(_avail_delete_url(t, league, venue, window))
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Cross-tournament authorization boundary
#
# Regression for codex review #13 round 1: a corrupt M2M row that links a
# venue from tournament B to a league in tournament A must not let
# tournament A operate on tournament B's venue. The DB does not enforce
# `Venue.leagues` ⊆ `Venue.tournament.leagues`, so the views must.
# ---------------------------------------------------------------------------


def _corrupt_cross_tournament_setup():
    """Build (tournament_a, league_a, tournament_b, venue_b) where
    venue_b.tournament == tournament_b but venue_b.leagues includes
    league_a (the corrupt invariant). Returns the four objects.

    Writes the through table directly to bypass the m2m_changed signal
    that now guards against exactly this invariant violation. This
    simulates pre-existing corrupt data (e.g. from a data migration
    that pre-dated the signal guard)."""
    from core.models import Venue

    t_a = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t_a, abbrev="IR")
    t_b = TournamentFactory(is_public=True)
    venue_b = VenueFactory(tournament=t_b, name="Stolen Field")
    # Bypass the m2m_changed signal — simulates corrupt DB state.
    Venue.leagues.through.objects.create(venue=venue_b, league=league_a)
    return t_a, league_a, t_b, venue_b


def test_cross_tournament_list_does_not_leak_other_tournament_venue(client):
    t_a, league_a, _, _venue_b = _corrupt_cross_tournament_setup()
    client.force_login(_host(t_a))
    response = client.get(_list_url(t_a, league_a))
    assert response.status_code == 200
    assert b"Stolen Field" not in response.content


def test_cross_tournament_detail_404s(client):
    t_a, league_a, _, venue_b = _corrupt_cross_tournament_setup()
    client.force_login(_host(t_a))
    response = client.get(_detail_url(t_a, league_a, venue_b))
    assert response.status_code == 404


def test_cross_tournament_edit_404s_and_does_not_rewrite_tournament(client):
    """The most dangerous path: a per-league edit POST in tournament A
    must not be allowed to mutate venue B's tournament FK or any other
    field. The view must 404 before the form runs."""
    t_a, league_a, _t_b, venue_b = _corrupt_cross_tournament_setup()
    original_tournament_id = venue_b.tournament_id
    client.force_login(_host(t_a))
    response = client.post(
        _edit_url(t_a, league_a, venue_b),
        data={"name": "Hijacked", "short_name": "HJ"},
    )
    assert response.status_code == 404
    venue_b.refresh_from_db()
    assert venue_b.tournament_id == original_tournament_id
    assert venue_b.name == "Stolen Field"


def test_cross_tournament_delete_404s(client):
    from core.models import Venue

    t_a, league_a, _, venue_b = _corrupt_cross_tournament_setup()
    client.force_login(_host(t_a))
    response = client.post(_delete_url(t_a, league_a, venue_b))
    assert response.status_code == 404
    assert Venue.objects.filter(pk=venue_b.pk).exists()


def test_cross_tournament_availability_create_404s(client):
    """A POST to availability_create under a corrupt cross-tournament
    venue URL must 404 before any availability row is written."""
    t_a, league_a, _, venue_b = _corrupt_cross_tournament_setup()
    client.force_login(_host(t_a))
    response = client.post(
        _avail_create_url(t_a, league_a, venue_b),
        data={
            "date": t_a.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 404
    assert venue_b.availability.count() == 0


def test_cross_tournament_availability_edit_404s(client):
    t_a, league_a, _, venue_b = _corrupt_cross_tournament_setup()
    window = VenueAvailabilityFactory(venue=venue_b)
    original_starts = window.starts_at
    client.force_login(_host(t_a))
    response = client.post(
        _avail_edit_url(t_a, league_a, venue_b, window),
        data={
            "date": t_a.start_date.isoformat(),
            "starts_at": "10:00",
            "ends_at": "11:00",
        },
    )
    assert response.status_code == 404
    window.refresh_from_db()
    assert window.starts_at == original_starts


def test_cross_tournament_availability_delete_404s(client):
    from soccer.models import VenueAvailability

    t_a, league_a, _, venue_b = _corrupt_cross_tournament_setup()
    window = VenueAvailabilityFactory(venue=venue_b)
    client.force_login(_host(t_a))
    response = client.post(_avail_delete_url(t_a, league_a, venue_b, window))
    assert response.status_code == 404
    assert VenueAvailability.objects.filter(pk=window.pk).exists()


# ---------------------------------------------------------------------------
# Guided "no dead-end" navigation: ``next`` carry-vs-consume + back link
#
# VenueCreateView CARRIES ``next`` (intermediate step) by redirecting to
# venue_detail with ``?next=`` preserved; AvailabilityCreateView CONSUMES
# it (terminal step that satisfies the precondition) by redirecting
# straight to the validated ``next``.
# ---------------------------------------------------------------------------


def test_venue_create_without_next_keeps_list_redirect(client):
    """No ``next`` -> existing behavior: redirect to the venue list."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1"},
    )
    assert response.status_code == 302
    assert response.url == _list_url(t, league)


def test_venue_create_with_next_carries_to_detail(client):
    """With ``next`` -> redirect to the new venue's detail page, carrying
    ``next`` so the host can immediately add an availability window."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    back = "/back/to/autoplace/"
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1", "next": back},
    )
    assert response.status_code == 302
    venue = t.venues.get(name="Field 01")
    detail = _detail_url(t, league, venue)
    assert response.url.startswith(detail)
    assert "next=%2Fback%2Fto%2Fautoplace%2F" in response.url


def test_venue_create_with_unsafe_next_falls_back_to_list(client):
    """An off-site ``next`` is ignored: redirect to the list, not the
    attacker URL, and no ``next`` is propagated."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t, league),
        data={"name": "Field 01", "short_name": "F1", "next": "https://evil.com"},
    )
    assert response.status_code == 302
    assert response.url == _list_url(t, league)


def test_availability_create_with_next_consumes_it(client):
    """Terminal step: redirect straight to the validated ``next``."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    back = "/back/to/autoplace/"
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
            "next": back,
        },
    )
    assert response.status_code == 302
    assert response.url == back


def test_availability_create_without_next_keeps_detail_redirect(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert response.url == _detail_url(t, league, venue)


def test_availability_create_with_unsafe_next_falls_back_to_detail(client):
    """Security regression: an off-site ``next`` must never be used in the
    redirect; fall back to the venue detail page."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, league, venue),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
            "next": "//evil.com/phish",
        },
    )
    assert response.status_code == 302
    assert response.url == _detail_url(t, league, venue)


def test_venue_list_exposes_next_url_and_renders_back_link(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(_list_url(t, league), {"next": back})
    assert response.status_code == 200
    assert response.context["next_url"] == back
    # Back link rendered and create link carries ``next`` (the template's
    # ``urlencode`` filter leaves ``/`` unescaped, which is a valid query
    # value the browser re-encodes on submit).
    assert back.encode() in response.content
    assert f"next={back}".encode() in response.content


def test_venue_detail_exposes_next_url_and_carries_on_add_window(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(_detail_url(t, league, venue), {"next": back})
    assert response.status_code == 200
    assert response.context["next_url"] == back
    assert f"next={back}".encode() in response.content


def test_venue_list_existing_row_link_carries_next(client):
    """The existing-venue row link (not just 'New venue') must carry
    ``next`` so a host fixing an already-created venue stays in the
    round-trip instead of getting stranded on the venue detail page."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(_list_url(t, league), {"next": back})
    detail = reverse(
        "tournament:venue_detail",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": venue.pk},
    )
    assert f"{detail}?next={back}".encode() in response.content


def test_venue_update_with_next_carries_to_detail(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.post(
        reverse(
            "tournament:venue_edit",
            kwargs={"slug": t.slug, "abbrev": "IR", "pk": venue.pk},
        ),
        data={"name": "Renamed 2", "short_name": "RN2", "next": back},
    )
    assert response.status_code == 302
    assert response.url.startswith(_detail_url(t, league, venue))
    assert "next=%2Fback%2Fto%2Fautoplace%2F" in response.url


def test_availability_form_without_next_has_no_bogus_next_field(client):
    """Regression: a form page rendered WITHOUT a real ``next`` must not
    emit a hidden ``next`` input — Django renders ``None`` as the string
    "None", which safe_next_url then accepts, corrupting the redirect on
    the ordinary (non-autoplace) edit path."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    venue = _make_pinned_venue(league)
    client.force_login(_host(t))
    url = reverse(
        "tournament:availability_create",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": venue.pk},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b'value="None"' not in response.content
    assert b'name="next"' not in response.content


def test_form_cancel_link_carries_next(client):
    """Cancelling out of a fix-flow form must keep the round-trip: the
    Cancel link carries ``next`` so the destination still shows the back
    link instead of stranding the host."""
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(
        reverse("tournament:venue_create", kwargs={"slug": t.slug, "abbrev": "IR"}),
        {"next": back},
    )
    cancel = reverse("tournament:venue_list", kwargs={"slug": t.slug, "abbrev": "IR"})
    assert append_next(cancel, back).encode() in response.content
