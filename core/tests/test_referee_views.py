"""Tests for Referee + RefereeAvailability CRUD views (referee host UI).

Referees are tournament-scoped (a direct FK to Tournament), so the URL
kwargs are ``slug`` (+ ``pk`` / ``aid``) — no league ``abbrev``. Mirrors
the auth/role/scoping idioms of ``test_venue_views.py`` /
``test_team_views.py``.
"""

import datetime
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone as dj_timezone

from core.models import TournamentMembership
from core.nav import append_next
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import RefereeAvailability, RefereeLeagueEligibility
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers (mirroring test_venue_views.py / test_team_views.py)
# ---------------------------------------------------------------------------


def _host(t):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.HOST)
    return user


def _editor(t):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=t, role=TournamentMembership.Role.EDITOR)
    return user


def _list_url(t):
    return reverse("tournament:referee_list", kwargs={"slug": t.slug})


def _detail_url(t, referee):
    return reverse(
        "tournament:referee_detail",
        kwargs={"slug": t.slug, "pk": referee.pk},
    )


def _create_url(t):
    return reverse("tournament:referee_create", kwargs={"slug": t.slug})


def _edit_url(t, referee):
    return reverse(
        "tournament:referee_edit",
        kwargs={"slug": t.slug, "pk": referee.pk},
    )


def _delete_url(t, referee):
    return reverse(
        "tournament:referee_delete",
        kwargs={"slug": t.slug, "pk": referee.pk},
    )


def _avail_create_url(t, referee):
    return reverse(
        "tournament:referee_availability_create",
        kwargs={"slug": t.slug, "pk": referee.pk},
    )


def _avail_edit_url(t, referee, window):
    return reverse(
        "tournament:referee_availability_edit",
        kwargs={"slug": t.slug, "pk": referee.pk, "aid": window.pk},
    )


def _avail_delete_url(t, referee, window):
    return reverse(
        "tournament:referee_availability_delete",
        kwargs={"slug": t.slug, "pk": referee.pk, "aid": window.pk},
    )


# ---------------------------------------------------------------------------
# RefereeListView / RefereeDetailView — read visibility
# ---------------------------------------------------------------------------


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    RefereeFactory(tournament=t)
    response = client.get(_list_url(t))
    assert response.status_code == 404


def test_list_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    response = client.get(_list_url(t))
    assert response.status_code == 200
    assert b"Lovelace" in response.content


def test_detail_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    referee = RefereeFactory(tournament=t)
    response = client.get(_detail_url(t, referee))
    assert response.status_code == 404


def test_detail_view_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    response = client.get(_detail_url(t, referee))
    assert response.status_code == 200
    assert b"Lovelace" in response.content


# ---------------------------------------------------------------------------
# Mutation auth gating: anon -> 302 login redirect; editor -> 403; host -> ok
# ---------------------------------------------------------------------------


def test_create_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    response = client.get(_create_url(t))
    assert response.status_code == 302
    assert "/accounts/login" in response.url


def test_create_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    client.force_login(_editor(t))
    response = client.get(_create_url(t))
    assert response.status_code == 403


def test_create_view_host_get_returns_form(client):
    t = TournamentFactory(is_public=True)
    client.force_login(_host(t))
    response = client.get(_create_url(t))
    assert response.status_code == 200


def test_edit_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    response = client.get(_edit_url(t, referee))
    assert response.status_code == 302
    assert "/accounts/login" in response.url


def test_edit_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    client.force_login(_editor(t))
    response = client.get(_edit_url(t, referee))
    assert response.status_code == 403


def test_edit_view_host_get_returns_form(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, first_name="Grace", last_name="Hopper")
    client.force_login(_host(t))
    response = client.get(_edit_url(t, referee))
    assert response.status_code == 200
    assert b"Hopper" in response.content


def test_delete_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    response = client.get(_delete_url(t, referee))
    assert response.status_code == 302
    assert "/accounts/login" in response.url


def test_delete_view_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    client.force_login(_editor(t))
    response = client.get(_delete_url(t, referee))
    assert response.status_code == 403


def test_delete_view_host_get_shows_confirmation(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, first_name="Goner", last_name="McGone")
    client.force_login(_host(t))
    response = client.get(_delete_url(t, referee))
    assert response.status_code == 200
    assert b"McGone" in response.content


def test_availability_create_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    response = client.get(_avail_create_url(t, referee))
    assert response.status_code == 302
    assert "/accounts/login" in response.url


def test_availability_create_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    client.force_login(_editor(t))
    response = client.post(
        _avail_create_url(t, referee),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 403


def test_availability_edit_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    window = RefereeAvailabilityFactory(referee=referee)
    client.force_login(_editor(t))
    response = client.get(_avail_edit_url(t, referee, window))
    assert response.status_code == 403


def test_availability_delete_editor_gets_403(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    window = RefereeAvailabilityFactory(referee=referee)
    client.force_login(_editor(t))
    response = client.post(_avail_delete_url(t, referee, window))
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# RefereeCreateView — create referee + eligibility
# ---------------------------------------------------------------------------


def test_create_host_post_creates_referee_and_eligibility(client):
    from soccer.models import Referee

    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    client.force_login(_host(t))
    response = client.post(
        _create_url(t),
        data={
            "first_name": "Ada",
            "last_name": "Lovelace",
            "active": True,
            "leagues": [ir.pk, vis.pk],
        },
    )
    assert response.status_code == 302
    referee = Referee.objects.get(tournament=t, last_name="Lovelace")
    # Tournament pinned by the view, not user-supplied.
    assert referee.tournament_id == t.pk
    assert set(
        RefereeLeagueEligibility.objects.filter(referee=referee).values_list("league_id", flat=True)
    ) == {ir.pk, vis.pk}
    assert response.url == _detail_url(t, referee)


# ---------------------------------------------------------------------------
# RefereeUpdateView — sync add + remove
# ---------------------------------------------------------------------------


def test_edit_host_post_renames_and_deselects_one_league(client):
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    vis = LeagueFactory(tournament=t, abbrev="VIS")
    referee = RefereeFactory(tournament=t, first_name="Old", last_name="Name")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    client.force_login(_host(t))
    response = client.post(
        _edit_url(t, referee),
        data={
            "first_name": "New",
            "last_name": "Name",
            "active": True,
            "leagues": [ir.pk],  # vis deselected
        },
    )
    assert response.status_code == 302
    referee.refresh_from_db()
    assert referee.first_name == "New"
    assert list(
        RefereeLeagueEligibility.objects.filter(referee=referee).values_list("league_id", flat=True)
    ) == [ir.pk]


# ---------------------------------------------------------------------------
# RefereeDetailView — availability + inline add form + eligible-league abbrevs
# ---------------------------------------------------------------------------


def test_detail_lists_availability_and_inline_form_for_host(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    RefereeAvailabilityFactory(referee=referee)
    client.force_login(_host(t))
    response = client.get(_detail_url(t, referee))
    assert response.status_code == 200
    # Availability window row rendered (09:00 from the factory default).
    assert b"09:00" in response.content
    # Inline add-window form present for a host (it POSTs to the
    # availability-create view).
    assert _avail_create_url(t, referee).encode() in response.content
    assert response.context["availability_form"] is not None


def test_detail_shows_eligible_league_abbrevs(client):
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    referee = RefereeFactory(tournament=t)
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    response = client.get(_detail_url(t, referee))
    assert response.status_code == 200
    assert b"IR" in response.content


# ---------------------------------------------------------------------------
# RefereeAvailabilityCreateView
# ---------------------------------------------------------------------------


def test_availability_create_host_inside_range_stores_aware_instant(client):
    t = TournamentFactory(is_public=True, timezone="Europe/Bratislava")
    referee = RefereeFactory(tournament=t)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, referee),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert response.url == _detail_url(t, referee)
    assert referee.availability.count() == 1
    window = referee.availability.get()
    tz = zoneinfo.ZoneInfo(t.timezone)
    expected_start = datetime.datetime.combine(t.start_date, datetime.time(9, 0), tzinfo=tz)
    assert not dj_timezone.is_naive(window.starts_at)
    # Equality is instant-wise: the form combined date+time in the
    # tournament tz and the DB round-trips the absolute instant (in UTC).
    assert window.starts_at == expected_start


def test_availability_create_outside_range_rerenders_no_row(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    outside = t.end_date + datetime.timedelta(days=5)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, referee),
        data={
            "date": outside.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    # RefereeAvailability.clean() rejects out-of-range windows outright,
    # so the form re-renders (200) and no row is written.
    assert response.status_code == 200
    assert referee.availability.count() == 0
    form = response.context["form"]
    assert not form.is_valid()
    assert any("date range" in " ".join(errs) for errs in form.errors.values())


# ---------------------------------------------------------------------------
# RefereeAvailabilityUpdateView / DeleteView
# ---------------------------------------------------------------------------


def test_availability_edit_host_changes_window(client):
    t = TournamentFactory(is_public=True, timezone="Europe/Bratislava")
    referee = RefereeFactory(tournament=t)
    window = RefereeAvailabilityFactory(referee=referee)
    client.force_login(_host(t))
    response = client.post(
        _avail_edit_url(t, referee, window),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "10:00",
            "ends_at": "11:30",
        },
    )
    assert response.status_code == 302
    window.refresh_from_db()
    tz = zoneinfo.ZoneInfo(t.timezone)
    assert window.starts_at == datetime.datetime.combine(
        t.start_date, datetime.time(10, 0), tzinfo=tz
    )
    assert window.ends_at == datetime.datetime.combine(
        t.start_date, datetime.time(11, 30), tzinfo=tz
    )


def test_availability_delete_host_removes_window(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    window = RefereeAvailabilityFactory(referee=referee)
    client.force_login(_host(t))
    response = client.post(_avail_delete_url(t, referee, window))
    assert response.status_code == 302
    assert not RefereeAvailability.objects.filter(pk=window.pk).exists()


# ---------------------------------------------------------------------------
# Cross-tournament / cross-referee scoping (404 boundary)
# ---------------------------------------------------------------------------


def test_detail_cross_tournament_pk_404s(client):
    """A referee pk from tournament B under tournament A's slug 404s."""
    t_a = TournamentFactory(is_public=True)
    t_b = TournamentFactory(is_public=True)
    referee_b = RefereeFactory(tournament=t_b)
    client.force_login(_host(t_a))
    url = reverse(
        "tournament:referee_detail",
        kwargs={"slug": t_a.slug, "pk": referee_b.pk},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_edit_cross_tournament_pk_404s(client):
    t_a = TournamentFactory(is_public=True)
    t_b = TournamentFactory(is_public=True)
    referee_b = RefereeFactory(tournament=t_b, first_name="Stolen", last_name="Ref")
    client.force_login(_host(t_a))
    url = reverse(
        "tournament:referee_edit",
        kwargs={"slug": t_a.slug, "pk": referee_b.pk},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_availability_edit_cross_referee_aid_404s(client):
    """A window owned by referee B is invisible under referee A's URL."""
    t = TournamentFactory(is_public=True)
    referee_a = RefereeFactory(tournament=t)
    referee_b = RefereeFactory(tournament=t)
    window_b = RefereeAvailabilityFactory(referee=referee_b)
    client.force_login(_host(t))
    response = client.get(_avail_edit_url(t, referee_a, window_b))
    assert response.status_code == 404


def test_availability_delete_cross_referee_aid_404s(client):
    t = TournamentFactory(is_public=True)
    referee_a = RefereeFactory(tournament=t)
    referee_b = RefereeFactory(tournament=t)
    window_b = RefereeAvailabilityFactory(referee=referee_b)
    client.force_login(_host(t))
    response = client.post(_avail_delete_url(t, referee_a, window_b))
    assert response.status_code == 404
    assert RefereeAvailability.objects.filter(pk=window_b.pk).exists()


# ---------------------------------------------------------------------------
# Delete protection (MatchReferee is PROTECT) + POST-only enforcement
# ---------------------------------------------------------------------------


def test_delete_blocked_when_referee_assigned_to_match(client):
    """``MatchReferee.referee`` is PROTECT; the view catches
    ProtectedError and re-renders with a message instead of 500."""
    from soccer.models import Referee

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t)
    stage = StageFactory(league=league)
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(9, 0), tzinfo=tz)
    match = MatchFactory(
        stage=stage,
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    referee = RefereeFactory(tournament=t)
    # Build the assignment in this referee's tournament so the PROTECT
    # relation actually points at the referee under test. The factory's
    # ``_create`` wires the covering availability + eligibility rows.
    assignment = MatchRefereeFactory(match=match, referee=referee)
    assert assignment.referee_id == referee.pk
    client.force_login(_host(t))
    response = client.post(_delete_url(t, referee))
    assert response.status_code == 200
    assert Referee.objects.filter(pk=referee.pk).exists()
    assert b"cannot be deleted" in response.content.lower()


def test_delete_http_DELETE_is_rejected(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    client.force_login(_host(t))
    response = client.delete(_delete_url(t, referee))
    assert response.status_code == 405


def test_availability_delete_http_DELETE_is_rejected(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    window = RefereeAvailabilityFactory(referee=referee)
    client.force_login(_host(t))
    response = client.delete(_avail_delete_url(t, referee, window))
    assert response.status_code == 405


# ---------------------------------------------------------------------------
# Round-1 review fixes: notes privacy + nulls-last ordering
# ---------------------------------------------------------------------------


def test_detail_notes_hidden_from_anon_on_public_tournament(client):
    """Referee notes are host-only operational text; an anonymous viewer of
    a public tournament must not see them (mirrors how team mentor fields
    are gated)."""
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, notes="SECRET-internal-note")
    response = client.get(_detail_url(t, referee))
    assert response.status_code == 200
    assert b"SECRET-internal-note" not in response.content


def test_detail_notes_visible_to_host(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, notes="SECRET-internal-note")
    client.force_login(_host(t))
    response = client.get(_detail_url(t, referee))
    assert b"SECRET-internal-note" in response.content


def test_list_orders_positionless_referee_last(client):
    """The list must honour the model's nulls-last position ordering even on
    SQLite (where a plain ORDER BY position puts NULLs first). The list view
    re-applies F('position').asc(nulls_last=True) explicitly because
    annotate(Count()) drops the model's Meta.ordering, keeping dev and prod
    identical."""
    t = TournamentFactory(is_public=True)
    RefereeFactory(tournament=t, position=None, last_name="Zzz", first_name="A")
    RefereeFactory(tournament=t, position=1, last_name="Aaa", first_name="B")
    client.force_login(_host(t))
    html = client.get(reverse("tournament:referee_list", kwargs={"slug": t.slug})).content
    # The positioned referee must appear before the position-less one.
    assert html.index(b"Aaa") < html.index(b"Zzz")


def test_edit_cannot_remove_eligibility_with_active_assignment(client):
    """Deselecting a league while the referee is still assigned to a match in
    that league is rejected — otherwise an ineligible referee would stay on
    an already-scheduled match (MatchReferee.clean only checks at assignment
    time)."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(9, 0), tzinfo=tz)
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=25)
    )
    referee = RefereeFactory(tournament=t)
    # The factory wires the covering availability + IR eligibility rows.
    MatchRefereeFactory(match=match, referee=referee)
    client.force_login(_host(t))
    response = client.post(
        _edit_url(t, referee),
        {
            "first_name": referee.first_name,
            "last_name": referee.last_name,
            "active": "on",
            "leagues": [],  # IR deselected while assigned
        },
    )
    assert response.status_code == 200  # re-render with error, not redirect
    assert RefereeLeagueEligibility.objects.filter(referee=referee, league=league).exists()
    assert b"assigned to matches" in response.content


def test_edit_cannot_deactivate_referee_with_active_assignment(client):
    """Symmetric to the eligibility guard: a referee assigned to matches
    cannot be flipped inactive without reassigning those matches first
    (MatchReferee.clean only rejects inactive referees at assignment time)."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    tz = zoneinfo.ZoneInfo(t.timezone)
    start = datetime.datetime.combine(t.start_date, datetime.time(9, 0), tzinfo=tz)
    match = MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=25)
    )
    referee = RefereeFactory(tournament=t, active=True)
    MatchRefereeFactory(match=match, referee=referee)  # wires IR eligibility + window
    client.force_login(_host(t))
    response = client.post(
        _edit_url(t, referee),
        {
            "first_name": referee.first_name,
            "last_name": referee.last_name,
            # active omitted => unchecked => False
            "leagues": [league.pk],
        },
    )
    assert response.status_code == 200  # re-render with error, not redirect
    referee.refresh_from_db()
    assert referee.active is True  # not deactivated
    assert b"Cannot deactivate" in response.content


# ---------------------------------------------------------------------------
# Guided "no dead-end" navigation: ``next`` carry-vs-consume + back link
#
# RefereeCreateView CARRIES ``next`` (intermediate step) by redirecting to
# referee_detail with ``?next=`` preserved; RefereeAvailabilityCreateView
# CONSUMES it (terminal step) by redirecting straight to validated ``next``.
# ---------------------------------------------------------------------------


def test_create_without_next_keeps_detail_redirect(client):
    from soccer.models import Referee

    t = TournamentFactory(is_public=True)
    client.force_login(_host(t))
    response = client.post(
        _create_url(t),
        data={"first_name": "Ada", "last_name": "Lovelace", "active": True},
    )
    assert response.status_code == 302
    referee = Referee.objects.get(tournament=t, last_name="Lovelace")
    assert response.url == _detail_url(t, referee)


def test_create_with_next_carries_to_detail(client):
    from soccer.models import Referee

    t = TournamentFactory(is_public=True)
    back = "/back/to/autoplace/"
    client.force_login(_host(t))
    response = client.post(
        _create_url(t),
        data={"first_name": "Ada", "last_name": "Lovelace", "active": True, "next": back},
    )
    assert response.status_code == 302
    referee = Referee.objects.get(tournament=t, last_name="Lovelace")
    assert response.url.startswith(_detail_url(t, referee))
    assert "next=%2Fback%2Fto%2Fautoplace%2F" in response.url


def test_create_with_unsafe_next_falls_back_to_detail(client):
    from soccer.models import Referee

    t = TournamentFactory(is_public=True)
    client.force_login(_host(t))
    response = client.post(
        _create_url(t),
        data={
            "first_name": "Ada",
            "last_name": "Lovelace",
            "active": True,
            "next": "https://evil.com",
        },
    )
    assert response.status_code == 302
    referee = Referee.objects.get(tournament=t, last_name="Lovelace")
    assert response.url == _detail_url(t, referee)


def test_availability_create_with_next_consumes_it(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    back = "/back/to/autoplace/"
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, referee),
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
    referee = RefereeFactory(tournament=t)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, referee),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
        },
    )
    assert response.status_code == 302
    assert response.url == _detail_url(t, referee)


def test_availability_create_with_unsafe_next_falls_back_to_detail(client):
    """Security regression: an off-site ``next`` must never be used in the
    redirect; fall back to the referee detail page."""
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    client.force_login(_host(t))
    response = client.post(
        _avail_create_url(t, referee),
        data={
            "date": t.start_date.isoformat(),
            "starts_at": "09:00",
            "ends_at": "12:00",
            "next": "//evil.com/phish",
        },
    )
    assert response.status_code == 302
    assert response.url == _detail_url(t, referee)


def test_referee_list_exposes_next_url_and_renders_back_link(client):
    t = TournamentFactory(is_public=True)
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(_list_url(t), {"next": back})
    assert response.status_code == 200
    assert response.context["next_url"] == back
    assert back.encode() in response.content
    # The template's ``urlencode`` filter leaves ``/`` unescaped.
    assert f"next={back}".encode() in response.content


def test_referee_detail_exposes_next_url_and_carries_on_inline_form(client):
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t)
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(_detail_url(t, referee), {"next": back})
    assert response.status_code == 200
    assert response.context["next_url"] == back
    # The inline add-window form carries ``next`` as a hidden input.
    assert back.encode() in response.content


def test_referee_list_existing_row_link_carries_next(client):
    """The existing-referee row link must carry ``next`` so a host fixing
    an already-created referee stays in the round-trip."""
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(_list_url(t), {"next": back})
    detail = reverse("tournament:referee_detail", kwargs={"slug": t.slug, "pk": referee.pk})
    assert f"{detail}?next={back}".encode() in response.content


def test_referee_update_with_next_carries_to_detail(client):
    t = TournamentFactory(is_public=True)
    ir = LeagueFactory(tournament=t, abbrev="IR")
    referee = RefereeFactory(tournament=t, first_name="Old", last_name="Name")
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.post(
        _edit_url(t, referee),
        data={
            "first_name": "New",
            "last_name": "Name",
            "active": True,
            "leagues": [ir.pk],
            "next": back,
        },
    )
    assert response.status_code == 302
    assert response.url.startswith(
        reverse("tournament:referee_detail", kwargs={"slug": t.slug, "pk": referee.pk})
    )
    assert "next=%2Fback%2Fto%2Fautoplace%2F" in response.url


def test_availability_form_without_next_has_no_bogus_next_field(client):
    """Regression: rendering a referee form page with no real ``next``
    must not emit a hidden ``next`` input carrying the string "None"."""
    t = TournamentFactory(is_public=True)
    referee = RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    client.force_login(_host(t))
    response = client.get(_detail_url(t, referee))  # inline add-window form
    assert response.status_code == 200
    assert b'value="None"' not in response.content
    assert b'name="next"' not in response.content


def test_form_cancel_link_carries_next(client):
    """Cancel out of a referee fix-flow form keeps ``next`` so the host
    is not stranded outside the round-trip."""
    t = TournamentFactory(is_public=True)
    client.force_login(_host(t))
    back = "/back/to/autoplace/"
    response = client.get(
        reverse("tournament:referee_create", kwargs={"slug": t.slug}),
        {"next": back},
    )
    cancel = reverse("tournament:referee_list", kwargs={"slug": t.slug})
    assert append_next(cancel, back).encode() in response.content
