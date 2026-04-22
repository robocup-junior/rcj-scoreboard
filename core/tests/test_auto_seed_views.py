"""Tests for StageEntryPopulateFromSourceView (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


_TOKEN_RE = re.compile(rb'name="confirmed_cut_token"\s+value="([^"]+)"')


def _extract_confirm_token(response_content):
    """Pull the confirmed_cut_token value out of the confirm
    template's hidden input. Returns the token string (decoded)
    or None if the content doesn't contain one."""
    match = _TOKEN_RE.search(response_content)
    return match.group(1).decode() if match else None


def _populate_url(stage):
    return reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _make_editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _se_target_with_source(*, tournament, league, source_stage, se_bracket_size=4):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league,
        order=source_stage.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source_stage)
    return target


class TestRouteAndMethod:
    def test_get_method_not_allowed(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(tournament=t, league=league, source_stage=source)
        client.force_login(_make_host(t))
        resp = client.get(_populate_url(target))
        assert resp.status_code == 405

    def test_anonymous_redirected_on_post(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(tournament=t, league=league, source_stage=source)
        resp = client.post(_populate_url(target))
        assert resp.status_code in (302, 403)  # redirect or forbidden

    def test_non_host_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(tournament=t, league=league, source_stage=source)
        user = UserFactory()
        client.force_login(user)
        resp = client.post(_populate_url(target))
        assert resp.status_code == 403

    def test_editor_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(tournament=t, league=league, source_stage=source)
        client.force_login(_make_editor(t))
        resp = client.post(_populate_url(target))
        assert resp.status_code == 403

    def test_wrong_league_in_url_404s(self, client):
        t = TournamentFactory(is_public=True)
        league_a = LeagueFactory(tournament=t, abbrev="IR")
        league_b = LeagueFactory(tournament=t, abbrev="VIS")
        source = StageFactory(league=league_a, order=1)
        target = _se_target_with_source(tournament=t, league=league_a, source_stage=source)
        client.force_login(_make_host(t))
        # URL pins league_b but stage is in league_a.
        url = reverse(
            "tournament:entry_populate_from_source",
            kwargs={"slug": t.slug, "abbrev": league_b.abbrev, "pk": target.pk},
        )
        assert client.post(url).status_code == 404


def _scored_rr_source(*, league, n_teams=4):
    """Minimal RR source with deterministic standings (T1 > T2 > ...)."""
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=f"T{i}", start_number=i) for i in range(1, n_teams + 1)
    ]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            m = MatchFactory(stage=source, home_team=home, away_team=away)
            m.status = Match.Status.COMPLETED
            m.home_goals = 1
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()
    return source, teams


class TestHappyPathView:
    def test_post_populates_entries_and_redirects(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=6)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=4,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target))

        assert resp.status_code == 302
        assert resp.url == reverse(
            "tournament:entry_list",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": target.pk},
        )
        assert target.entries.count() == 4
        assert list(target.entries.order_by("seed").values_list("team__name", flat=True)) == [
            "T1",
            "T2",
            "T3",
            "T4",
        ]

    def test_success_flash_mentions_count_and_source(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=4)
        target = _se_target_with_source(tournament=t, league=league, source_stage=source)
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("4" in m and source.name in m for m in msgs)


class TestErrorFlashes:
    def test_supply_short_flashes_error(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=2)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=4,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("N=4" in m and "A=2" in m for m in msgs)
        assert target.entries.count() == 0

    def test_target_has_matches_flashes_error(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=4)
        target = _se_target_with_source(tournament=t, league=league, source_stage=source)
        MatchFactory(stage=target)  # scheduled match
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("reset fixtures" in m.lower() for m in msgs)

    def test_missing_seed_source_flashes_error(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        # No seed_source_stage set.
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("seed_source_stage" in m for m in msgs)


def _source_with_cut_tie(league):
    """Same shape as soccer.tests — duplicated here to keep the view
    test file self-contained."""
    from soccer.models import STAGE_TYPE_ROUND_ROBIN

    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    a = TeamFactory(league=league, name="Alpha", start_number=1)
    b = TeamFactory(league=league, name="Bravo", start_number=2)
    c = TeamFactory(league=league, name="Charlie", start_number=3)
    for x in (a, b, c):
        StageEntryFactory(stage=source, team=x)
    reporter = UserFactory()
    for home, away in ((a, b), (b, c), (c, a)):
        m = MatchFactory(stage=source, home_team=home, away_team=away)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = reporter
        m.reported_at = timezone.now()
        m.save()
    return source, (a, b, c)


class TestTieAtCutConfirmTemplate:
    def test_first_post_renders_confirm_template(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target))

        assert resp.status_code == 200
        assert b"Alpha" in resp.content
        assert b"Bravo" in resp.content
        assert b"Charlie" in resp.content
        assert b"Confirm and populate" in resp.content
        assert target.entries.count() == 0  # no writes

    def test_confirm_post_commits(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, (a, _b, c) = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        # First POST — tie-at-cut modal shown, no writes.
        resp1 = client.post(_populate_url(target))
        assert resp1.status_code == 200

        # Resolve the tie: give C a loss (change C vs A from 1-0 to 0-2).
        # Now A > B > C in ranking; cut at position 2 is clean.
        m = Match.objects.get(stage=source, home_team=c, away_team=a)
        m.home_goals = 0
        m.away_goals = 2
        m.home_points = None
        m.away_points = None
        m.save()

        # Second POST: the tie is resolved between POSTs, so the
        # service sees no tie at all and commits regardless of
        # what token (if any) the confirm form carries.
        resp2 = client.post(_populate_url(target))

        assert resp2.status_code == 302
        assert target.entries.count() == 2
        assert list(target.entries.order_by("seed").values_list("team__name", flat=True)) == [
            "Alpha",
            "Bravo",
        ]

    def test_confirm_template_marks_qualifies_against_target_n(self, client):
        """The confirm table's "qualifies for target" column must be
        based on rank <= N, NOT Row.qualifies (source-config-based)."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _source_with_cut_tie(league)
        # Give the source num_qualifiers=1 so Row.qualifies for the
        # source would say only the top row qualifies — but the target
        # N=2 means rank 1 AND 2 qualify. If the template reads the
        # wrong field the counts won't match.
        source.soccer_config.num_qualifiers = 1
        source.soccer_config.save()
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target))

        content = resp.content.decode()
        # Two "qualifies for target = True" rows expected (ranks 1, 2)
        # out of the tied run of three.
        assert content.count("target-yes") == 2
        assert content.count("target-no") == 1


class TestConfirmRerun:
    def test_confirm_after_source_flip_reshows_modal(self, client):
        """Source state shifted after the modal rendered: a new
        team joined and clearly qualifies at rank 1. Even though
        the tied team SET is unchanged ({A,B,C} still), the
        qualifying set changed (Alpha+Bravo before, Delta+Alpha
        after). The snapshot binding catches this and re-renders
        the modal instead of committing a decision the host never
        agreed to.
        """
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, (a, b, c) = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        # First POST — modal shows A/B/C tied; host captures token.
        resp1 = client.post(_populate_url(target))
        assert resp1.status_code == 200
        assert target.entries.count() == 0
        token = _extract_confirm_token(resp1.content)
        assert token, "confirm template must expose confirmed_cut_token"

        # Introduce 'Delta' with start_number=0 that beats everyone.
        d = TeamFactory(league=league, name="Delta", start_number=0)
        StageEntryFactory(stage=source, team=d)
        reporter = UserFactory()
        for opponent in (a, b, c):
            m = MatchFactory(stage=source, home_team=d, away_team=opponent)
            m.status = Match.Status.COMPLETED
            m.home_goals = 3
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()

        # Replay the OLD token — tied set still {A,B,C} but
        # qualifying set shifted from {A,B} to {Delta, A}. Service
        # refuses and re-renders the modal.
        resp2 = client.post(_populate_url(target), {"confirmed_cut_token": token})
        assert resp2.status_code == 200
        assert target.entries.count() == 0

    def test_confirm_with_fresh_token_commits(self, client):
        """End-to-end happy path: host takes the token from the
        first POST and replays it verbatim. Service commits the
        seen top-N because nothing changed between POSTs."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _abc = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp1 = client.post(_populate_url(target))
        assert resp1.status_code == 200
        token = _extract_confirm_token(resp1.content)

        resp2 = client.post(_populate_url(target), {"confirmed_cut_token": token})
        assert resp2.status_code == 302
        # Fallback orders A (start=1) before B (start=2).
        assert list(target.entries.order_by("seed").values_list("team__name", flat=True)) == [
            "Alpha",
            "Bravo",
        ]

    def test_confirm_with_forged_token_reshows_modal(self, client):
        """A confirm POST carrying an unsigned or garbage token
        parses to None, treated as no confirmation. Modal
        re-renders; no writes."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _abc = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp = client.post(
            _populate_url(target),
            {"confirmed_cut_token": "not-a-signed-token"},
        )
        assert resp.status_code == 200
        assert target.entries.count() == 0

    def test_confirm_after_source_resolve_commits_silently(self, client):
        """Source tie resolved itself between first POST and confirm
        POST; service commits without re-rendering."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, (a, _b, c) = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t,
            league=league,
            source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp1 = client.post(_populate_url(target))
        assert resp1.status_code == 200

        # Break the tie: flip C vs A from C-win 1:0 to A-win 2:0.
        # Now A beats both B and C (6 pts), while B beats C and loses
        # to A (3 pts), and C loses to both (0 pts). Clear ranking: A, B, C.
        m = Match.objects.get(stage=source, home_team=c, away_team=a)
        m.home_goals = 0
        m.away_goals = 2
        # Clear persisted points so Match.save() recalculates from goals.
        m.home_points = None
        m.away_points = None
        m.save()

        resp2 = client.post(_populate_url(target), {"confirmed": "1"})
        assert resp2.status_code == 302
        assert target.entries.count() == 2
        assert list(target.entries.order_by("seed").values_list("team__name", flat=True)) == [
            "Alpha",
            "Bravo",
        ]
