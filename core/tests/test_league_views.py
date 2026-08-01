"""Tests for League list / detail / create / update / delete views (#11)."""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _soccer_league_payload(name="Infrared", abbrev="IR", **overrides):
    payload = {
        "name": name,
        "abbrev": abbrev,
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }
    payload.update(overrides)
    return payload


def _rescue_league_payload(name="Rescue Line", abbrev="RL", subleague="line", **overrides):
    payload = {
        "name": name,
        "abbrev": abbrev,
        "league_type": "rescue",
        "rescue_subleague": subleague,
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# LeagueListView
# ---------------------------------------------------------------------------


def test_list_view_public_tournament_is_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_list_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 404


def test_list_view_private_tournament_visible_to_member(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    user = UserFactory()
    TournamentMembershipFactory(
        user=user,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(user)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200


def test_list_view_hides_chrome_for_read_only_user(client):
    """Non-host readers should not see the 'New league' or Edit/Delete
    buttons. Exact-string check is fragile; use a sentinel."""
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"New league" not in response.content


def test_list_view_shows_chrome_for_host(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 200
    assert b"New league" in response.content


def test_list_view_orders_leagues_by_order_field(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="Z", name="Zed", order=3)
    LeagueFactory(tournament=t, abbrev="A", name="Alpha", order=1)
    LeagueFactory(tournament=t, abbrev="M", name="Mid", order=2)
    url = reverse("tournament:league_list", kwargs={"slug": t.slug})
    response = client.get(url)
    body = response.content.decode()
    assert body.index("Alpha") < body.index("Mid") < body.index("Zed")


# ---------------------------------------------------------------------------
# LeagueCreateView
# ---------------------------------------------------------------------------


def test_create_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


def test_create_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 404


def test_create_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.get(url)
    assert response.status_code == 403


def test_create_view_host_creates_and_redirects(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, _soccer_league_payload(abbrev="ir"))
    assert response.status_code == 302
    detail_url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    assert response["Location"] == detail_url
    assert t.leagues.count() == 1
    league = t.leagues.get()
    assert league.name == "Infrared"
    assert league.abbrev == "IR"
    assert league.order == 1


def test_create_view_auto_appends_order(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    LeagueFactory(tournament=t, order=1)
    LeagueFactory(tournament=t, order=2)
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, _soccer_league_payload(name="Third", abbrev="THIRD"))
    assert response.status_code == 302
    assert t.leagues.get(abbrev="THIRD").order == 3


def test_create_view_duplicate_abbrev_rerenders_with_error(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})
    response = client.post(url, _soccer_league_payload(name="Infrared v2", abbrev="IR"))
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.count() == 1


def test_create_view_rescue_league_requires_subleague(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})

    response = client.post(url, _rescue_league_payload(subleague=""))
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.count() == 0
    assert "rescue_subleague" in response.context["form"].errors


@pytest.mark.parametrize(
    "subleague,expected_stage_type",
    [
        ("line", "line"),
        ("line_entry", "line"),
        ("maze", "maze"),
        ("maze_entry", "maze"),
        ("simulation", "simulation"),
    ],
)
def test_create_view_rescue_league_provisions_main_and_tc_stages(
    client, subleague, expected_stage_type
):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})

    response = client.post(url, _rescue_league_payload(subleague=subleague))
    assert response.status_code == 302, getattr(response, "context", {}).get("form")

    league = t.leagues.get(abbrev="RL")
    assert league.rescue_subleague == subleague
    stages = list(league.stages.order_by("order"))
    assert [s.name for s in stages] == ["Main competition", "Technical Challenge"]
    assert stages[0].stage_type == expected_stage_type
    assert stages[1].stage_type == "technical_challenge"
    assert stages[0].league_app == "rescue"
    assert stages[1].league_app == "rescue"


def test_create_view_soccer_league_provisions_no_stages(client):
    t = TournamentFactory(is_public=False)
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    url = reverse("tournament:league_create", kwargs={"slug": t.slug})

    response = client.post(url, _soccer_league_payload())
    assert response.status_code == 302
    league = t.leagues.get(abbrev="IR")
    assert league.stages.count() == 0


# ---------------------------------------------------------------------------
# LeagueDetailView
# ---------------------------------------------------------------------------


def test_detail_view_public_tournament_is_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_detail_view_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_detail_view_unknown_abbrev_404s(client):
    t = TournamentFactory(is_public=True)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "NOPE"},
    )
    response = client.get(url)
    assert response.status_code == 404


def test_detail_view_lowercase_abbrev_resolves_same_league(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "ir"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Infrared" in response.content


def test_detail_view_shows_stages_in_order(client):
    from core.tests.factories import StageFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league, name="Finals", order=2)
    StageFactory(league=league, name="Groups", order=1)
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert body.index("Groups") < body.index("Finals")


def test_detail_view_host_stage_create_link_matches_league_type(client):
    t = TournamentFactory(is_public=False)
    soccer = LeagueFactory(tournament=t, abbrev="SOC", name="Soccer", order=1)
    rescue = LeagueFactory(
        tournament=t,
        abbrev="RSC",
        name="Rescue",
        league_type="rescue",
        points_win=None,
        points_draw=None,
        points_loss=None,
        order=2,
    )
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)

    soccer_response = client.get(
        reverse("tournament:league_detail", kwargs={"slug": t.slug, "abbrev": soccer.abbrev})
    )
    soccer_html = soccer_response.content.decode()
    soccer_create_url = reverse(
        "tournament:stage_create", kwargs={"slug": t.slug, "abbrev": soccer.abbrev}
    )
    rescue_create_url = reverse(
        "rescue:stage_create", kwargs={"slug": t.slug, "abbrev": soccer.abbrev}
    )
    assert soccer_response.status_code == 200
    assert "+ New soccer stage" in soccer_html
    assert soccer_create_url in soccer_html
    assert "+ New Rescue stage" not in soccer_html
    assert rescue_create_url not in soccer_html

    rescue_response = client.get(
        reverse("tournament:league_detail", kwargs={"slug": t.slug, "abbrev": rescue.abbrev})
    )
    rescue_html = rescue_response.content.decode()
    soccer_create_url = reverse(
        "tournament:stage_create", kwargs={"slug": t.slug, "abbrev": rescue.abbrev}
    )
    rescue_create_url = reverse(
        "rescue:stage_create", kwargs={"slug": t.slug, "abbrev": rescue.abbrev}
    )
    assert rescue_response.status_code == 200
    assert "+ New Rescue stage" in rescue_html
    assert rescue_create_url in rescue_html
    assert "+ New soccer stage" not in rescue_html
    assert soccer_create_url not in rescue_html


# ---------------------------------------------------------------------------
# LeagueDetailView — "Up next" panel
# ---------------------------------------------------------------------------


def _detail_url(league):
    return reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_detail_view_lists_next_scheduled_matches(client):
    """The league page surfaces upcoming (scheduled) matches in time
    order so a viewer sees what plays next, not just the standings."""
    import datetime

    from django.utils import timezone

    from core.tests.factories import StageFactory, TeamFactory
    from soccer.tests.factories import MatchFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    base = timezone.now() + datetime.timedelta(hours=1)
    later = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Late Home"),
        away_team=TeamFactory(league=league, name="Late Away"),
        scheduled_start=base + datetime.timedelta(hours=2),
    )
    sooner = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Soon Home"),
        away_team=TeamFactory(league=league, name="Soon Away"),
        scheduled_start=base,
    )

    resp = client.get(_detail_url(league))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert "Up next" in body
    assert "Soon Home" in body and "Late Home" in body
    # Sooner match must render before the later one (time order).
    assert body.index("Soon Home") < body.index("Late Home")
    ctx_pks = [m.pk for m in resp.context["upcoming_matches"]]
    assert ctx_pks == [sooner.pk, later.pk]


def test_detail_view_upcoming_excludes_completed_and_byes(client):
    import datetime

    from django.utils import timezone

    from core.tests.factories import StageFactory, TeamFactory
    from soccer.models import Match
    from soccer.tests.factories import MatchFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    base = timezone.now() + datetime.timedelta(hours=1)
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Done Home"),
        away_team=TeamFactory(league=league, name="Done Away"),
        status=Match.Status.COMPLETED,
        home_goals=3,
        away_goals=1,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
        scheduled_start=base,
    )
    MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Bye Home"),
        away_team=None,
        is_bye=True,
    )

    resp = client.get(_detail_url(league))
    assert list(resp.context["upcoming_matches"]) == []
    body = resp.content.decode()
    assert "Done Home" not in body
    assert "Bye Home" not in body


def test_detail_view_upcoming_is_capped(client):
    import datetime

    from django.utils import timezone

    from core.league_views import UPCOMING_MATCHES_LIMIT
    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    base = timezone.now() + datetime.timedelta(hours=1)
    for i in range(UPCOMING_MATCHES_LIMIT + 3):
        MatchFactory(stage=stage, scheduled_start=base + datetime.timedelta(minutes=i))

    resp = client.get(_detail_url(league))
    assert len(resp.context["upcoming_matches"]) == UPCOMING_MATCHES_LIMIT
    # The header reports the true total, not the capped slice length.
    total = UPCOMING_MATCHES_LIMIT + 3
    assert resp.context["upcoming_total"] == total
    assert f"next {UPCOMING_MATCHES_LIMIT} of {total}" in resp.content.decode()


def test_detail_view_upcoming_unscheduled_sorts_last_and_renders_tbd(client):
    """A SCHEDULED match with no kickoff time sorts after timed matches
    (nulls-last) and renders as 'TBD' under a 'Time to be scheduled' head."""
    import datetime

    from django.utils import timezone

    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    timed = MatchFactory(stage=stage, scheduled_start=timezone.now() + datetime.timedelta(hours=1))
    tbd = MatchFactory(stage=stage, scheduled_start=None)

    resp = client.get(_detail_url(league))
    assert [m.pk for m in resp.context["upcoming_matches"]] == [timed.pk, tbd.pk]
    body = resp.content.decode()
    assert "TBD" in body
    assert "Time to be scheduled" in body


def test_detail_view_upcoming_multistage_flag_and_stage_tag(client):
    """When the queue spans >1 stage the flag is True and each row is
    tagged with its stage; a single-stage queue is untagged."""
    import datetime

    from django.utils import timezone

    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    base = timezone.now() + datetime.timedelta(hours=1)

    # Single stage → flag False, no stage tag on the rows.
    groups = StageFactory(league=league, name="Group Stage", order=1)
    MatchFactory(stage=groups, scheduled_start=base)
    resp = client.get(_detail_url(league))
    assert resp.context["upcoming_multistage"] is False
    assert '<span class="pill mute">Group Stage</span>' not in resp.content.decode()

    # Add a second stage with its own scheduled match → flag True, tags shown.
    finals = StageFactory(league=league, name="Finals", order=2)
    MatchFactory(stage=finals, scheduled_start=base + datetime.timedelta(minutes=30))
    resp = client.get(_detail_url(league))
    assert resp.context["upcoming_multistage"] is True
    assert '<span class="pill mute">Finals</span>' in resp.content.decode()


def test_detail_view_upcoming_link_only_for_scorekeepers(client):
    """Rows link to match edit for scorekeepers; viewers get a plain
    div with no edit link."""
    import datetime

    from django.utils import timezone

    from core.models import TournamentMembership
    from core.tests.factories import StageFactory, UserFactory
    from soccer.tests.factories import MatchFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    MatchFactory(stage=stage, scheduled_start=timezone.now() + datetime.timedelta(hours=1))
    url = _detail_url(league)

    # Anonymous viewer of a public tournament: plain div, no edit link.
    anon_body = client.get(url).content.decode()
    assert '<div class="upnext-link"' in anon_body
    assert '<a class="upnext-link"' not in anon_body

    # Host (a scorekeeper): the row is an anchor to match edit.
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)
    host_body = client.get(url).content.decode()
    assert '<a class="upnext-link" href' in host_body


def test_detail_view_upcoming_day_subhead_splits_on_tournament_local_day(client):
    """Day subheads are grouped in the tournament's timezone, so two
    matches that straddle local midnight get two separate heads even
    when they share a UTC day."""
    import datetime

    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    # Sydney is UTC+10 in June (no DST): 13:00Z = 23:00 local, 15:00Z =
    # 01:00 next local day — same UTC day, different Sydney days.
    t = TournamentFactory(is_public=True, timezone="Australia/Sydney")
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    utc = datetime.UTC
    MatchFactory(stage=stage, scheduled_start=datetime.datetime(2026, 6, 27, 13, 0, tzinfo=utc))
    MatchFactory(stage=stage, scheduled_start=datetime.datetime(2026, 6, 27, 15, 0, tzinfo=utc))

    body = client.get(_detail_url(league)).content.decode()
    assert body.count("upnext-dayhead") == 2


def test_detail_view_renders_manage_entries_link_per_stage(client):
    """Every stage row surfaces a 'Manage entries' link so any
    tournament viewer can reach the StageEntry list. Read-gating lives
    at the target view; this link is always visible."""
    from core.tests.factories import StageFactory

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, name="Groups")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Manage entries" in response.content
    entries_url = reverse(
        "tournament:entry_list",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    ).encode()
    assert entries_url in response.content


def test_detail_view_hides_unfreeze_when_no_frozen_entries(client):
    """Hosts see Edit/Delete/Manage, but no Unfreeze button when the
    stage has no frozen entries (the common case in #14's lifetime)."""
    import datetime as _dt

    from core.models import TournamentMembership
    from core.tests.factories import (
        StageEntryFactory,
        StageFactory,
        TournamentMembershipFactory,
        UserFactory,
    )

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league, name="Groups")
    host = UserFactory()
    TournamentMembershipFactory(user=host, tournament=t, role=TournamentMembership.Role.HOST)
    client.force_login(host)

    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Unfreeze" not in response.content
    # Now freeze an entry and the button appears.
    s2 = StageFactory(league=league, name="Playoffs")
    StageEntryFactory(
        stage=s2,
        frozen_at=_dt.datetime(2099, 4, 19, tzinfo=_dt.UTC),
    )
    response = client.get(url)
    assert b"Unfreeze" in response.content


def test_detail_view_unfreeze_button_hidden_for_editor(client):
    import datetime as _dt

    from core.models import TournamentMembership
    from core.tests.factories import (
        StageEntryFactory,
        StageFactory,
        TournamentMembershipFactory,
        UserFactory,
    )

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, frozen_at=_dt.datetime(2099, 4, 19, tzinfo=_dt.UTC))
    editor = UserFactory()
    TournamentMembershipFactory(user=editor, tournament=t, role=TournamentMembership.Role.EDITOR)
    client.force_login(editor)

    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    # Frozen badge may still appear (read-only info), but the button is
    # host-only chrome.
    assert b"Unfreeze" not in response.content


# ---------------------------------------------------------------------------
# LeagueUpdateView
# ---------------------------------------------------------------------------


def test_update_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_update_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_update_view_host_renames_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, _soccer_league_payload(name="Infrared (renamed)", abbrev="IRR"))
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.name == "Infrared (renamed)"
    assert league.abbrev == "IRR"


def test_update_view_rejects_duplicate_abbrev(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    LeagueFactory(tournament=t, abbrev="VIS")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_edit",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, _soccer_league_payload(name="Renamed", abbrev="VIS"))
    assert response.status_code == 200  # re-render


# ---------------------------------------------------------------------------
# LeagueDeleteView
# ---------------------------------------------------------------------------


def test_delete_view_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_delete_view_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_delete_view_host_gets_confirmation_page(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"confirm_abbrev" in response.content


def test_delete_view_empty_league_deletes_on_matching_confirm(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_list",
        kwargs={"slug": t.slug},
    )
    assert t.leagues.count() == 0


def test_delete_view_mismatched_confirm_rerenders(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "WRONG"})
    assert response.status_code == 200
    assert t.leagues.count() == 1


def test_delete_view_league_with_teams_is_refused_even_on_matching_confirm(client):
    """AC #5 end-to-end: a league with any team row cannot be deleted
    even when the host types the abbrev correctly. Asserts both the
    league AND the team survive the refusal - the entire refusal is
    all-or-nothing, not just a view-level redirect that happens to
    leave one of the two rows behind.
    """
    from core.tests.factories import TeamFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    team = TeamFactory(league=league)
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(url, {"confirm_abbrev": "IR"})
    assert response.status_code == 200  # re-render, not redirect
    assert t.leagues.filter(pk=league.pk).exists()
    # Team is still there - not silently cascade-deleted.
    assert league.teams.filter(pk=team.pk).exists()
    # Error message references teams.
    assert b"team" in response.content.lower()


def test_delete_view_rejects_http_delete_method(client):
    """DELETE /t/<slug>/leagues/<abbrev>/delete/ must not bypass the
    typed-abbrev confirmation. http_method_names strips 'delete'."""
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=t,
        role=TournamentMembership.Role.HOST,
    )
    client.force_login(host)
    url = reverse(
        "tournament:league_delete",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.delete(url)
    assert response.status_code == 405
    assert t.leagues.count() == 1


def test_league_detail_shows_teams_link(client):
    """The league detail page must expose a 'Teams' link pointing
    at the league-scoped team list (the only navigation path now
    that the top-level Teams nav entry is gone)."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )
    response = client.get(url)
    assert response.status_code == 200
    expected_href = reverse(
        "tournament:team_list",
        kwargs={"slug": t.slug, "abbrev": league.abbrev},
    )
    assert expected_href.encode("utf-8") in response.content
    assert b"Teams" in response.content


# ---------------------------------------------------------------------------
# TestStageFixtureSummary
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestStageFixtureSummary:
    def test_se_stage_with_matches_shows_match_and_round_counts(self, client):
        """A frozen single-elim stage renders 'N matches · M rounds'
        next to the ❄ frozen pill on the league detail page.
        """
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_single_elim
        from soccer.models import STAGE_TYPE_SINGLE_ELIM
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_single_elim(stage)  # creates matches + freezes entries

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        # 3 matches (2 SF + 1 F), 2 rounds.
        assert b"3 matches" in resp.content
        assert b"2 rounds" in resp.content

    def test_rr_stage_with_matches_shows_counts(self, client):
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_round_robin
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_round_robin(stage)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        # 4 teams, rr_legs=1 → 6 matches, 3 rounds.
        assert b"6 matches" in resp.content
        assert b"3 rounds" in resp.content

    def test_swiss_stage_with_matches_shows_counts(self, client):
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_swiss_round
        from soccer.models import STAGE_TYPE_SWISS
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_swiss_round(stage)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        assert b"2 matches" in resp.content
        assert b"1 round" in resp.content

    def test_unfrozen_stage_shows_no_counts(self, client):
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        # No matches → no count phrase rendered (zero-match short-circuit).
        # Check for digit+matches pattern to avoid false positives from
        # other page text.
        import re

        body = resp.content.decode()
        assert not re.search(r"\d+ matches", body)
        assert not re.search(r"\d+ rounds?", body)

    def test_se_16_team_bracket_bucketed_round_count(self, client):
        """Regression: R16 labels have TWO colons in the code
        (prefix:R16:i). An earlier version of `_fixture_summary` used
        `rsplit(":", 1)` and turned each R16 match into its own
        bucket, reporting ~11 rounds for a 16-team no-bronze bracket
        instead of 4.
        """
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_single_elim
        from soccer.models import STAGE_TYPE_SINGLE_ELIM
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=16)
        for _ in range(16):
            StageEntryFactory(stage=stage)
        generate_single_elim(stage)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        # 16-team no-bronze: 8 R16 + 4 QF + 2 SF + 1 F = 15 matches, 4 rounds.
        assert b"15 matches" in resp.content
        assert b"4 rounds" in resp.content

    def test_rr_odd_n_shows_correct_round_count(self, client):
        """Regression: the league-detail RR round-count formula used
        (n-1) unconditionally, which is wrong for odd n. A 5-team
        single-leg RR produces 5 Berger rounds, not 4.
        """
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_round_robin
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(5):
            StageEntryFactory(stage=stage)
        generate_round_robin(stage)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp = client.get(url)
        # 5 teams, rr_legs=1 → C(5,2) = 10 matches, 5 rounds (odd-n).
        assert b"10 matches" in resp.content
        assert b"5 rounds" in resp.content

    def test_league_detail_query_budget_is_bounded(self, client, django_assert_max_num_queries):
        """Regression: ``_fixture_summary`` was called per-stage in a
        loop, producing O(stages) queries on a public page. The fix
        batches into a bounded number of queries regardless of stage
        count.
        """
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import (
            generate_round_robin,
            generate_single_elim,
            generate_swiss_round,
        )
        from soccer.models import (
            STAGE_TYPE_ROUND_ROBIN,
            STAGE_TYPE_SINGLE_ELIM,
            STAGE_TYPE_SWISS,
        )
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True, has_third_place_match=False)
        league = LeagueFactory(tournament=t)
        # Mix of all three stage types, all with generated fixtures.
        for i in range(3):
            rr = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=i * 3 + 1)
            SoccerStageConfigFactory(stage=rr, rr_legs=1)
            for _ in range(4):
                StageEntryFactory(stage=rr)
            generate_round_robin(rr)

            se = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=i * 3 + 2)
            SoccerStageConfigFactory(stage=se, se_bracket_size=4)
            for _ in range(4):
                StageEntryFactory(stage=se)
            generate_single_elim(se)

            sw = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS, order=i * 3 + 3)
            SoccerStageConfigFactory(stage=sw, swiss_rounds=3)
            for _ in range(4):
                StageEntryFactory(stage=sw)
            generate_swiss_round(sw)

        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        # 9 stages, 3 types. Before the batching fix, would be ~27+
        # queries just for _fixture_summary. Budget allows up to 30 to
        # leave headroom for base template queries (user, tournament,
        # league, stages annotation, etc.) without pinning the exact
        # count too tightly.
        with django_assert_max_num_queries(30):
            resp = client.get(url)
        assert resp.status_code == 200
        # Sanity: all stages rendered with counts.
        assert b"6 matches" in resp.content  # RR 4-team
        assert b"3 matches" in resp.content  # SE 4-team no-bronze
        assert b"2 matches" in resp.content  # Swiss R1 4-team

    def test_rr_round_count_is_stable_across_config_edits(self, client):
        """Regression: `_summarise_one` previously multiplied by the
        current mutable `soccer_config.rr_legs`. Editing the config
        after freeze retroactively shifted the displayed round count
        even though no fixtures changed. The fix derives rr_legs
        from the persisted match data.
        """
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_round_robin
        from soccer.models import STAGE_TYPE_ROUND_ROBIN, SoccerStageConfig
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_round_robin(stage)  # 6 matches, 3 rounds
        url = reverse(
            "tournament:league_detail",
            kwargs={"slug": t.slug, "abbrev": league.abbrev},
        )
        resp_before = client.get(url)
        assert b"6 matches" in resp_before.content
        assert b"3 rounds" in resp_before.content

        # Now edit the config — but do not regenerate. Use .update()
        # to bypass any clean() that might refuse an edit post-freeze.
        SoccerStageConfig.objects.filter(stage=stage).update(rr_legs=2)
        resp_after = client.get(url)
        # Round count must stay 3, not jump to 6, because no new matches
        # were generated.
        assert b"6 matches" in resp_after.content
        assert b"3 rounds" in resp_after.content
        assert b"6 rounds" not in resp_after.content
