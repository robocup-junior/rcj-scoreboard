"""Tests for the stage progress view (#49)."""

import datetime as dt
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import StageRound, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
    VenueFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    SoccerStageConfigFactory,
    VenueAvailabilityFactory,
)

pytestmark = pytest.mark.django_db

SCORE_SEPARATOR = "\N{EN DASH}"


def _editor_client(client, tournament):
    """Log a freshly-built editor in; return (client, user)."""
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    client.force_login(user)
    return client, user


def _progress_url(tournament, league, stage):
    return reverse(
        "soccer:stage_progress",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _reported(stage, status, **kwargs):
    """Seed a terminal match (COMPLETED / CANCELLED / WITHDRAWN_FORFEIT)
    with the reporter + goal/points shape Match invariants require. The
    SCHEDULED shape needs none of this and should go through
    ``MatchFactory`` directly.
    """
    t = stage.league.tournament
    base = {
        "stage": stage,
        "status": status,
        "reported_by": UserFactory(),
        "reported_at": timezone.now(),
    }
    if status == Match.Status.COMPLETED:
        base["home_goals"] = kwargs.pop("home_goals", 3)
        base["away_goals"] = kwargs.pop("away_goals", 0)
    elif status == Match.Status.WITHDRAWN_FORFEIT:
        base["home_goals"] = 0
        base["away_goals"] = 0
        base["home_points"] = t.points_win
        base["away_points"] = 0
    elif status == Match.Status.CANCELLED:
        # cancelled rejects any result fields; reporter fields aren't
        # required by invariants but don't hurt either, and keeping the
        # helper uniform avoids special-casing at the call-site.
        base.pop("reported_by")
        base.pop("reported_at")
    base.update(kwargs)
    return MatchFactory(**base)


class TestProgressViewResolves:
    def test_editor_gets_200(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200


class TestProgressViewPermissions:
    """Mirrors EditorRequiredMixin contract (core.mixins)."""

    def _setup(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        return t, league, stage

    def test_editor_gets_200(self, client):
        t, league, stage = self._setup()
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200

    def test_host_gets_200(self, client):
        t, league, stage = self._setup()
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        client.force_login(user)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200

    def test_anon_private_gets_404(self, client):
        # _RoleGuardedMixin runs visibility FIRST: private + anon → 404.
        t, league, stage = self._setup()
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 404

    def test_anon_public_redirects_to_login(self, client):
        # Public tournament: visibility passes; anon lacks auth → login redirect.
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 302
        assert "/accounts/login/" in resp.url

    def test_non_member_on_public_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league)
        viewer = UserFactory()
        client.force_login(viewer)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 403

    def test_stage_under_wrong_league_gives_404(self, client):
        t = TournamentFactory(is_public=False)
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        stage_under_a = StageFactory(league=league_a)
        client, _ = _editor_client(client, t)
        url = reverse(
            "soccer:stage_progress",
            kwargs={
                "slug": t.slug,
                "abbrev": league_b.abbrev,
                "pk": stage_under_a.pk,
            },
        )
        resp = client.get(url)
        assert resp.status_code == 404


class TestProgressHeaderCounts:
    """Counts come from run_state. Byes excluded; cancelled /
    withdrawn_forfeit count as 'reported', not 'outstanding'."""

    def _rr_stage(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        return t, league, stage

    def test_all_scheduled_shows_0_of_N_reported(self, client):
        t, league, stage = self._rr_stage()
        for _ in range(3):
            MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "0 of 3 matches reported" in html
        assert "3 outstanding" in html

    def test_completed_and_scheduled_mix(self, client):
        t, league, stage = self._rr_stage()
        _reported(stage, Match.Status.COMPLETED, group=1)
        _reported(stage, Match.Status.COMPLETED, group=1)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "2 of 3 matches reported" in html
        assert "1 outstanding" in html

    def test_byes_excluded(self, client):
        t, league, stage = self._rr_stage()
        _reported(stage, Match.Status.COMPLETED, group=1)
        # is_bye auto-fills goals/points/status — it only needs
        # away_team cleared (the MatchFactory default sets one, which
        # the bye invariant refuses).
        MatchFactory(
            stage=stage,
            is_bye=True,
            away_team=None,
            group=1,
        )
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "1 of 1 matches reported" in html
        assert "0 outstanding" in html

    def test_cancelled_and_withdrawn_not_outstanding(self, client):
        t, league, stage = self._rr_stage()
        _reported(stage, Match.Status.COMPLETED, group=1)
        _reported(stage, Match.Status.CANCELLED, group=1)
        _reported(stage, Match.Status.WITHDRAWN_FORFEIT, group=1)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Only SCHEDULED is outstanding.
        assert "3 of 4 matches reported" in html
        assert "1 outstanding" in html


class TestProgressRoundRobinGrouping:
    """RR stages group matches by Match.group."""

    def _mk(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        return t, league, stage

    def test_two_groups_render_as_separate_sections(self, client):
        t, league, stage = self._mk()
        MatchFactory(stage=stage, group=1, sequence=1)
        MatchFactory(stage=stage, group=1, sequence=2)
        MatchFactory(stage=stage, group=2, sequence=3)
        MatchFactory(stage=stage, group=2, sequence=4)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Group 1" in html
        assert "Group 2" in html
        assert html.index("Group 1") < html.index("Group 2")

    def test_matches_within_group_ordered_by_sequence(self, client):
        t, league, stage = self._mk()
        MatchFactory(stage=stage, group=1, sequence=3, code="RR-C")
        MatchFactory(stage=stage, group=1, sequence=1, code="RR-A")
        MatchFactory(stage=stage, group=1, sequence=2, code="RR-B")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert html.index("RR-A") < html.index("RR-B") < html.index("RR-C")

    def test_single_group_still_renders_section(self, client):
        t, league, stage = self._mk()
        MatchFactory(stage=stage, group=1, sequence=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Group 1" in html


class TestProgressSwissGrouping:
    """Swiss stages group matches by Match.stage_round.index."""

    def _mk_swiss(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        return t, league, stage

    def test_two_rounds_render_as_separate_sections(self, client):
        t, league, stage = self._mk_swiss()
        round1 = StageRound.objects.create(stage=stage, index=1)
        round2 = StageRound.objects.create(stage=stage, index=2)
        MatchFactory(stage=stage, stage_round=round1, sequence=1, code="R1-A")
        MatchFactory(stage=stage, stage_round=round1, sequence=2, code="R1-B")
        MatchFactory(stage=stage, stage_round=round2, sequence=3, code="R2-A")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Round 1" in html
        assert "Round 2" in html
        assert html.index("Round 1") < html.index("Round 2")
        assert html.index("R1-A") < html.index("R1-B") < html.index("R2-A")

    def test_single_round_renders_as_round_1(self, client):
        t, league, stage = self._mk_swiss()
        round1 = StageRound.objects.create(stage=stage, index=1)
        MatchFactory(stage=stage, stage_round=round1, sequence=1)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Round 1" in html

    def test_swiss_match_without_stage_round_does_not_crash(self, client):
        """A Swiss stage whose matches predate the Swiss flip (no
        stage_round) must render, not 500. Guards against a null
        deref in _swiss_sections."""
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        # Create the stage as RR so MatchFactory doesn't require stage_round.
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        MatchFactory(stage=stage, group=1, sequence=1, code="RR-A")
        # Flip to Swiss via a queryset .update() that bypasses clean().
        from core.models import Stage

        Stage.objects.filter(pk=stage.pk).update(stage_type=STAGE_TYPE_SWISS)
        # Also clear the group field to avoid RR group clutter — optional.
        # Match already has stage_round=None (RR default) and group=1. The
        # Match rows now look like a Swiss stage whose round was never
        # scheduled. The view must render rather than 500.
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        html = resp.content.decode()
        # Fallback section title appears.
        assert "Unscheduled round" in html
        # The match is rendered.
        assert "RR-A" in html


class TestProgressSEGrouping:
    """SE stages group matches by a label derived from Match.code."""

    def _mk_se(self):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        return t, league, stage

    def test_quarters_semis_final_order(self, client):
        t, league, stage = self._mk_se()
        MatchFactory(stage=stage, sequence=1, code="SOC#2:QF1")
        MatchFactory(stage=stage, sequence=2, code="SOC#2:QF2")
        MatchFactory(stage=stage, sequence=3, code="SOC#2:QF3")
        MatchFactory(stage=stage, sequence=4, code="SOC#2:QF4")
        MatchFactory(stage=stage, sequence=5, code="SOC#2:SF1")
        MatchFactory(stage=stage, sequence=6, code="SOC#2:SF2")
        MatchFactory(stage=stage, sequence=7, code="SOC#2:F")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Quarter-finals" in html
        assert "Semi-finals" in html
        assert "Final" in html
        assert html.index("Quarter-finals") < html.index("Semi-finals") < html.index("Final")

    def test_round_of_16_label(self, client):
        t, league, stage = self._mk_se()
        MatchFactory(stage=stage, sequence=1, code="SOC#2:R16:1")
        MatchFactory(stage=stage, sequence=2, code="SOC#2:R16:2")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Round of 16" in html

    def test_bronze_match_label(self, client):
        t, league, stage = self._mk_se()
        MatchFactory(stage=stage, sequence=6, code="SOC#2:SF1")
        MatchFactory(stage=stage, sequence=7, code="SOC#2:SF2")
        MatchFactory(stage=stage, sequence=8, code="SOC#2:3RD")
        MatchFactory(stage=stage, sequence=9, code="SOC#2:F")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Third place" in html
        assert html.index("Semi-finals") < html.index("Third place")


def _tag_contains_text(html, tag, text):
    text_pattern = r"\s+".join(re.escape(part) for part in text.split())
    pattern = rf"<{tag}\b[^>]*>[\s\S]*?{text_pattern}[\s\S]*?</{tag}>"
    return re.search(pattern, html, flags=re.IGNORECASE) is not None


def _td_contains_all(html, *texts):
    cell_pattern = r"<td\b[^>]*>[\s\S]*?</td>"
    for cell in re.findall(cell_pattern, html, flags=re.IGNORECASE):
        normalized = " ".join(cell.split())
        if all(text in normalized for text in texts):
            return True
    return False


def _td_with_data_label_contains(html, label, text):
    label_pattern = re.escape(label)
    text_pattern = r"\s+".join(re.escape(part) for part in text.split())
    pattern = (
        rf"<td\b[^>]*\bdata-label=[\"']{label_pattern}[\"'][^>]*>"
        rf"[\s\S]*?{text_pattern}[\s\S]*?</td>"
    )
    return re.search(pattern, html, flags=re.IGNORECASE) is not None


def _td_with_data_label_contains_all(html, label, *texts):
    label_pattern = re.escape(label)
    cell_pattern = (
        rf"<td\b[^>]*\bdata-label=[\"']{label_pattern}[\"'][^>]*>"
        r"[\s\S]*?</td>"
    )
    for cell in re.findall(cell_pattern, html, flags=re.IGNORECASE):
        normalized = " ".join(cell.split())
        if all(text in normalized for text in texts):
            return True
    return False


def _td_links_to(html, href):
    escaped_href = re.escape(href)
    pattern = (
        r"<td\b[^>]*>[\s\S]*?"
        rf"<a\b[^>]*href=[\"']{escaped_href}[\"'][^>]*>[\s\S]*?</a>"
        r"[\s\S]*?</td>"
    )
    return re.search(pattern, html, flags=re.IGNORECASE) is not None


class TestProgressTableReadability:
    def test_scheduled_round_robin_match_renders_as_table_cells(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        home = TeamFactory(league=league, name="Red Giants")
        away = TeamFactory(league=league, name="Blue Sharks")
        venue = VenueFactory(tournament=t, name="Pitch A")
        start = timezone.make_aware(dt.datetime(2026, 5, 1, 9, 30))
        VenueAvailabilityFactory(
            venue=venue,
            date=start.date(),
            starts_at=dt.time(9, 0),
            ends_at=dt.time(17, 0),
        )
        match = MatchFactory(
            stage=stage,
            group=1,
            sequence=1,
            code="RR-A",
            home_team=home,
            away_team=away,
            scheduled_start=start,
            venue=venue,
            duration=dt.timedelta(minutes=25),
        )
        referee = RefereeFactory(
            tournament=t,
            first_name="Alice",
            last_name="Smith",
        )
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=timezone.make_aware(dt.datetime(2026, 5, 1, 8, 0)),
            ends_at=timezone.make_aware(dt.datetime(2026, 5, 1, 18, 0)),
        )
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        MatchRefereeFactory(match=match, referee=referee, role="main")

        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        edit_url = reverse(
            "soccer:match_edit",
            kwargs={"slug": t.slug, "code": match.code},
        )
        html = resp.content.decode()

        assert "<table" in html
        assert 'class="progress-list"' not in html
        for heading in (
            "Match",
            "Teams",
            "Status / result",
            "Kickoff",
            "Venue",
            "Referees",
            "Action",
        ):
            assert _tag_contains_text(html, "th", heading)
        assert _tag_contains_text(html, "td", "RR-A")
        assert _td_contains_all(html, "Red Giants", "Blue Sharks")
        assert _td_with_data_label_contains_all(html, "Status / result", "Scheduled", "—")
        assert _td_contains_all(html, "Fri 1 May", "10:30")
        assert _tag_contains_text(html, "td", "Pitch A")
        assert _tag_contains_text(html, "td", "AS")
        assert _td_links_to(html, edit_url)

    def test_match_edit_link_has_row_specific_accessible_name(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        home = TeamFactory(league=league, name="Red Giants")
        away = TeamFactory(league=league, name="Blue Sharks")
        match = MatchFactory(
            stage=stage,
            group=1,
            sequence=1,
            code="RR-A",
            home_team=home,
            away_team=away,
        )

        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        edit_url = reverse(
            "soccer:match_edit",
            kwargs={"slug": t.slug, "code": match.code},
        )
        html = resp.content.decode()

        link = re.search(
            rf"<a\b(?=[^>]*\bhref=[\"']{re.escape(edit_url)}[\"'])[^>]*>",
            html,
            flags=re.IGNORECASE,
        )
        assert link is not None
        assert re.search(
            r"\baria-label=[\"']Open RR-A: Red Giants vs Blue Sharks[\"']",
            link.group(0),
            flags=re.IGNORECASE,
        )

    def test_table_cells_include_mobile_data_labels(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        MatchFactory(stage=stage, group=1, sequence=1, code="MOB-A")

        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()

        progress_rows = re.findall(r"<tr\b[^>]*>[\s\S]*?</tr>", html, flags=re.IGNORECASE)
        row_html = next(row for row in progress_rows if "MOB-A" in row)
        cell_labels = re.findall(
            r"<td\b[^>]*\bdata-label=[\"']([^\"']+)[\"'][^>]*>",
            row_html,
            flags=re.IGNORECASE,
        )

        assert cell_labels == [
            "Match",
            "Teams",
            "Status / result",
            "Kickoff",
            "Venue",
            "Referees",
            "Action",
        ]

    def test_completed_match_renders_status_result_cell_with_score(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        _reported(
            stage,
            Match.Status.COMPLETED,
            home_goals=3,
            away_goals=1,
            group=1,
            sequence=1,
            code="RES-A",
        )

        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()

        assert _tag_contains_text(html, "th", "Status / result")
        assert _td_with_data_label_contains_all(
            html,
            "Status / result",
            "Completed",
            f"3{SCORE_SEPARATOR}1",
        )

    def test_missing_schedule_metadata_renders_explicit_table_copy(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        MatchFactory(
            stage=stage,
            group=1,
            sequence=1,
            scheduled_start=None,
            venue=None,
        )

        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()

        assert "<table" in html
        assert _tag_contains_text(html, "td", "No kickoff")
        assert _tag_contains_text(html, "td", "No venue")
        assert _tag_contains_text(html, "td", "No refs")


class TestProgressRowFields:
    """Each row exposes code, teams (or placeholders), status, venue,
    scheduled_start, referee initials, and links to match_edit."""

    def test_row_shows_team_names_when_resolved(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        home = TeamFactory(league=league, name="Red Giants")
        away = TeamFactory(league=league, name="Blue Sharks")
        MatchFactory(
            stage=stage,
            group=1,
            sequence=1,
            home_team=home,
            away_team=away,
            code="RR-A",
        )
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Red Giants" in html
        assert "Blue Sharks" in html

    def test_row_shows_placeholder_when_unresolved(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        MatchFactory(
            stage=stage,
            sequence=1,
            code="SOC#2:F",
            home_team=None,
            away_team=None,
            home_placeholder="Winner of SF1",
            away_placeholder="Winner of SF2",
        )
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Winner of SF1" in html
        assert "Winner of SF2" in html

    def test_row_links_to_match_edit(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        match = MatchFactory(stage=stage, group=1, sequence=1, code="RR-A")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        edit_url = reverse(
            "soccer:match_edit",
            kwargs={"slug": t.slug, "code": match.code},
        )
        html = resp.content.decode()
        assert edit_url in html

    def test_row_shows_status_pill(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        _reported(stage, Match.Status.COMPLETED, group=1, sequence=1)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1, sequence=2)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "status-completed" in html
        assert "status-scheduled" in html

    def test_row_shows_venue_when_placed(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        venue = VenueFactory(tournament=t, name="Pitch A")
        MatchFactory(stage=stage, group=1, sequence=1, venue=venue)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "Pitch A" in html

    def test_row_shows_scheduled_start_when_placed(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        start = timezone.make_aware(dt.datetime(2026, 5, 1, 9, 30))
        MatchFactory(stage=stage, group=1, sequence=1, scheduled_start=start)
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        # Tournament-day view: format is "D j M H:i" rendered in the
        # tournament's own timezone (TournamentFactory default is
        # Europe/London, which is BST = UTC+1 in May). The match start
        # is stored aware-UTC at 09:30 -> 10:30 BST. Year is omitted
        # because every match is in the same tournament year; leading
        # zero on the hour keeps the grid aligned.
        assert "Fri 1 May" in html
        assert "10:30" in html

    def test_row_shows_referee_initials_when_assigned(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        venue = VenueFactory(tournament=t)
        start = timezone.make_aware(dt.datetime(2026, 5, 1, 9, 30))
        date = start.date()
        VenueAvailabilityFactory(
            venue=venue,
            date=date,
            starts_at=dt.time(9, 0),
            ends_at=dt.time(17, 0),
        )
        match = MatchFactory(
            stage=stage,
            group=1,
            sequence=1,
            venue=venue,
            scheduled_start=start,
            duration=dt.timedelta(minutes=25),
        )
        referee = RefereeFactory(
            tournament=t,
            first_name="Alice",
            last_name="Smith",
        )
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=timezone.make_aware(dt.datetime(2026, 5, 1, 8, 0)),
            ends_at=timezone.make_aware(dt.datetime(2026, 5, 1, 18, 0)),
        )
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        MatchRefereeFactory(match=match, referee=referee, role="main")
        client, _ = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        html = resp.content.decode()
        assert "AS" in html


class TestProgressRefresh:
    def test_refresh_link_targets_same_url(self, client):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        MatchFactory(stage=stage, group=1, sequence=1)
        client, _ = _editor_client(client, t)
        url = _progress_url(t, league, stage)
        resp = client.get(url)
        html = resp.content.decode()
        assert f'href="{url}"' in html
        assert "Refresh" in html


class TestProgressQueryBudget:
    """Ceiling contract: doubling the match count must NOT double
    queries. Early warning for N+1 regressions."""

    def test_query_count_bounded_on_rr(self, client, django_assert_max_num_queries):
        t = TournamentFactory(is_public=False)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        # Enough matches that an N+1 would blow past the budget.
        for i in range(1, 11):
            MatchFactory(stage=stage, group=1, sequence=i)
        client, _ = _editor_client(client, t)
        # Warm the client cache so auth/session queries don't pollute the count.
        client.get(_progress_url(t, league, stage))
        # Ceiling of 32: auth + session middleware (toast poll, tournament
        # access list, region-admin check, membership lookup, league/stage
        # sidebar, team count, session update savepoint), tournament /
        # league / stage fetches, soccer stage config, run_state status
        # counts, stage-entry grouping, next-stage lookup, completed-match
        # results, matches queryset with select_related (stage_round,
        # home_team, away_team, venue) as one JOIN, referee prefetch as a
        # single IN query, plus a cushion. A regression that N+1s on
        # matches (e.g. drops the prefetch_related or select_related) will
        # blow past this.
        with django_assert_max_num_queries(32):
            resp = client.get(_progress_url(t, league, stage))
            assert resp.status_code == 200


class TestNextRoundCta:
    def _swiss_stage(self):
        from soccer.tests.factories import make_swiss_stage_with_completed_round_1

        t, league, stage, _teams = make_swiss_stage_with_completed_round_1()
        return t, league, stage

    def _make_host(self, tournament):
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=tournament, role=TournamentMembership.Role.HOST
        )
        return user

    def test_host_sees_cta_on_swiss_progress(self, client):
        t, league, stage = self._swiss_stage()
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["is_host"] is True
        assert resp.context["next_round_actionable"] is True
        body = resp.content.decode()
        assert "Generate next round" in body
        # CTA must point at the next-round confirm URL.
        confirm_url = reverse(
            "tournament:stage_next_round_confirm",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert confirm_url in body

    def test_editor_does_not_see_cta(self, client):
        t, league, stage = self._swiss_stage()
        client, _user = _editor_client(client, t)
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["is_host"] is False
        assert resp.context["next_round_actionable"] is False
        assert "Generate next round" not in resp.content.decode()

    def test_no_cta_on_round_robin_stage(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.context["next_round_actionable"] is False
        assert "Generate next round" not in resp.content.decode()

    def test_no_cta_on_single_elim_stage(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.context["next_round_actionable"] is False
        assert "Generate next round" not in resp.content.decode()


class TestNextRoundCtaActionability:
    """When ``next_round_actionable`` is False -- because some precondition
    fails -- the CTA must be hidden, even for hosts on Swiss stages. Direct
    URL access to the confirm page is still allowed (the host can read the
    disabled-reason there).
    """

    def _make_host(self, tournament):
        user = UserFactory()
        TournamentMembershipFactory(
            user=user, tournament=tournament, role=TournamentMembership.Role.HOST
        )
        return user

    def test_cta_hidden_when_no_round_1(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        # No StageRound -> "Round 1 has been generated" precondition fails.
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["next_round_actionable"] is False
        assert "Generate next round" not in resp.content.decode()

    def test_cta_hidden_when_previous_round_incomplete(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        # One scheduled match in round 1 -> "Previous round complete" fails.
        MatchFactory(
            stage=stage,
            stage_round=rd1,
            home_team=teams[0],
            away_team=teams[1],
            status=Match.Status.SCHEDULED,
        )
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["next_round_actionable"] is False
        assert "Generate next round" not in resp.content.decode()

    def test_cta_hidden_when_max_rounds_reached(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        # Three completed rounds -> target=4 exceeds max=3.
        for round_index in (1, 2, 3):
            rd = StageRoundFactory(stage=stage, index=round_index)
            for home, away in ((teams[0], teams[1]), (teams[2], teams[3])):
                MatchFactory(
                    stage=stage,
                    stage_round=rd,
                    home_team=home,
                    away_team=away,
                    status=Match.Status.COMPLETED,
                    home_goals=1,
                    away_goals=0,
                    reported_by=UserFactory(),
                    reported_at=timezone.now(),
                )
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["next_round_actionable"] is False
        assert "Generate next round" not in resp.content.decode()

    def test_cta_visible_when_round_1_complete_and_under_max(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        teams = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in teams:
            StageEntryFactory(stage=stage, team=team)
        rd1 = StageRoundFactory(stage=stage, index=1)
        for home, away in ((teams[0], teams[1]), (teams[2], teams[3])):
            MatchFactory(
                stage=stage,
                stage_round=rd1,
                home_team=home,
                away_team=away,
                status=Match.Status.COMPLETED,
                home_goals=2,
                away_goals=1,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
            )
        client.force_login(self._make_host(t))
        resp = client.get(_progress_url(t, league, stage))
        assert resp.status_code == 200
        assert resp.context["next_round_actionable"] is True
        assert "Generate next round" in resp.content.decode()
