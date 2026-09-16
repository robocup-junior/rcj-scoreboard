"""Integration tests for the results-entry grid (#28)."""

import datetime as _dt
import json as _json
from urllib.parse import quote

import pytest
from django.urls import reverse
from django.utils import timezone as _tz

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


_URL_SAFE = "!$&'()*+,;=/~:@"


def _tournament_with_match(public=True):
    tournament = TournamentFactory(is_public=public)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.SCHEDULED,
    )
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _today_in(tournament):
    """Today as the given tournament sees it (its IANA timezone)."""
    import zoneinfo

    return _tz.now().astimezone(zoneinfo.ZoneInfo(tournament.timezone)).date()


class TestResultsEntryURLs:
    def test_grid_url_reverses(self):
        tournament, _ = _tournament_with_match()
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        assert url == f"/t/{tournament.slug}/matches/enter/"

    def test_result_json_url_reverses(self):
        tournament, match = _tournament_with_match()
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        expected = f"/t/{tournament.slug}/matches/{quote(match.code, safe=_URL_SAFE)}/result.json"
        assert url == expected


class TestGridGet:
    def test_editor_sees_scheduled_match(self, client):
        tournament, match = _tournament_with_match()
        today = _today_in(tournament)
        Match.objects.filter(pk=match.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 200
        assert match.code.encode() in response.content
        # Row carries submit URL + hidden version.
        submit_url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert f'data-submit-url="{submit_url}"'.encode() in response.content
        assert b'name="version"' in response.content

    def test_non_scheduled_matches_excluded(self, client):
        tournament, scheduled = _tournament_with_match()
        today = _today_in(tournament)
        Match.objects.filter(pk=scheduled.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        league = scheduled.stage.league
        completed = MatchFactory(
            stage=scheduled.stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(11, 0))),
        )
        Match.objects.filter(pk=completed.pk).update(status=Match.Status.COMPLETED)
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert scheduled.code.encode() in response.content
        assert completed.code.encode() not in response.content


class TestGridJumpForm:
    def test_grid_renders_jump_form(self, client):
        # The "Jump to match code" form lives in the grid header (#28
        # rehoming). It posts to soccer:dashboard_jump_to_match (the URL
        # name is a backwards-compat artefact; the form's home is the grid).
        tournament, _ = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        action = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})
        assert f'action="{action}"'.encode() in response.content
        assert b'name="code"' in response.content


class TestGridPermissions:
    def test_anonymous_public_redirects_to_login(self, client):
        tournament, _ = _tournament_with_match(public=True)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_anonymous_private_404s(self, client):
        tournament, _ = _tournament_with_match(public=False)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 404

    def test_member_not_editor_forbidden(self, client):
        tournament, _ = _tournament_with_match(public=True)
        non_member = UserFactory()
        client.force_login(non_member)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert response.status_code == 403


class TestGridFilters:
    def test_filter_by_league(self, client):
        tournament, a = _tournament_with_match()
        other_league = LeagueFactory(tournament=tournament, abbrev="OTHER")
        other_stage = StageFactory(league=other_league)
        b = MatchFactory(
            stage=other_stage,
            home_team=TeamFactory(league=other_league),
            away_team=TeamFactory(league=other_league),
            status=Match.Status.SCHEDULED,
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"league": a.stage.league.abbrev, "date": "all"})
        assert a.code.encode() in response.content
        assert b.code.encode() not in response.content

    def test_filter_by_venue(self, client):
        from core.tests.factories import VenueFactory

        tournament, a = _tournament_with_match()
        venue = VenueFactory(tournament=tournament)
        Match.objects.filter(pk=a.pk).update(venue=venue)
        b = MatchFactory(
            stage=a.stage,
            home_team=TeamFactory(league=a.stage.league),
            away_team=TeamFactory(league=a.stage.league),
            status=Match.Status.SCHEDULED,
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"venue": venue.id, "date": "all"})
        assert a.code.encode() in response.content
        assert b.code.encode() not in response.content

    def test_filter_by_date(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        b = MatchFactory(
            stage=a.stage,
            home_team=TeamFactory(league=a.stage.league),
            away_team=TeamFactory(league=a.stage.league),
            status=Match.Status.SCHEDULED,
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"date": today.isoformat()})
        assert a.code.encode() in response.content
        assert b.code.encode() not in response.content

    def test_invalid_date_silently_dropped(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"date": "bogus"})
        assert response.status_code == 200
        assert a.code.encode() in response.content

    def test_default_shows_all_dates(self, client):
        # No date= param → no date filter. Editors landing on the page see
        # every scheduled match across the tournament; nothing is hidden
        # until they choose a specific date. Two matches on different days
        # are both required so this assertion would not silently pass on
        # an empty grid.
        tournament, future_match = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=future_match.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        league = future_match.stage.league
        today_match = MatchFactory(
            stage=future_match.stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        assert today_match.code.encode() in response.content
        assert future_match.code.encode() in response.content

    def test_default_date_uses_tournament_timezone(self, client):
        # 22:00 UTC on 2026-04-22 is 09:00 on 2026-04-23 in Asia/Tokyo. The
        # grid must show this match as "tomorrow" for a Tokyo tournament,
        # not as "today" — and a literal `?date=2026-04-23` filter must hit it.
        import zoneinfo

        tournament = TournamentFactory(is_public=True, timezone="Asia/Tokyo")
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        late_evening_utc = _dt.datetime(2026, 4, 22, 22, 0, tzinfo=_dt.UTC)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
            scheduled_start=late_evening_utc,
        )
        tokyo = zoneinfo.ZoneInfo("Asia/Tokyo")
        tokyo_date = late_evening_utc.astimezone(tokyo).date()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        # Filter by the Tokyo-local date (2026-04-23) — must match.
        response = client.get(url, {"date": tokyo_date.isoformat()})
        assert match.code.encode() in response.content
        # Filter by the UTC date (2026-04-22) — must NOT match.
        response = client.get(url, {"date": "2026-04-22"})
        assert match.code.encode() not in response.content

    def test_date_all_returns_all_rows(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url, {"date": "all"})
        assert a.code.encode() in response.content

    def test_invalid_tournament_timezone_falls_back_to_utc(self, client):
        # A corrupted tournament.timezone (e.g. via direct DB edit or
        # fixture import) must not 500 the grid; we log + render against
        # UTC so editors keep working while a host fixes the value.
        # Probe BOTH halves of the contract: the page returns 200 with no
        # filter applied, and an explicit `?date=` filter still computes
        # in UTC (not Django's TIME_ZONE). UTC-today is used so the test
        # stays stable across DST boundaries without freezing time.
        tournament = TournamentFactory(is_public=True)
        # Bypass the model validator with a raw .update() so an invalid
        # IANA string actually lands in the row (full_clean would reject it).
        type(tournament).objects.filter(pk=tournament.pk).update(timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        utc_today = _tz.now().astimezone(_dt.UTC).date()
        utc_tomorrow = utc_today + _dt.timedelta(days=1)
        match_today_utc = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
            scheduled_start=_dt.datetime.combine(utc_today, _dt.time(12, 0), tzinfo=_dt.UTC),
        )
        match_tomorrow_utc = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
            scheduled_start=_dt.datetime.combine(utc_tomorrow, _dt.time(12, 0), tzinfo=_dt.UTC),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        # No date= param → no filter; both matches appear regardless of tz.
        response = client.get(url)
        assert response.status_code == 200
        assert match_today_utc.code.encode() in response.content
        assert match_tomorrow_utc.code.encode() in response.content
        # Explicit `?date=<utc-today>` filter must compute the day window
        # in UTC since the tournament's tz is unparseable. UTC-today
        # appears, UTC-tomorrow does not.
        response = client.get(url, {"date": utc_today.isoformat()})
        assert response.status_code == 200
        assert match_today_utc.code.encode() in response.content
        assert match_tomorrow_utc.code.encode() not in response.content


def _post_json(client, url, body):
    # Django's test client sets csrftoken automatically when enforce_csrf_checks
    # is False (default), so no X-CSRFToken header is required for the happy path.
    return client.post(url, data=_json.dumps(body), content_type="application/json")


class TestJSONHappyPath:
    def test_completes_match_and_returns_json(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {"home_goals": 3, "away_goals": 1, "version": match.version},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["code"] == match.code
        assert body["home_goals"] == 3
        assert body["away_goals"] == 1
        assert body["version"] == match.version + 1
        assert body["propagation_failed"] is False

        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_goals == 3
        assert match.away_goals == 1
        assert match.reported_by == editor
        assert match.reported_at is not None

    def test_completion_clears_referee_confirmations(self, client):
        # A host completing via the grid enters the result by hand; any prior
        # referee-app confirmation no longer applies. _build_completion_payload
        # resets both flags to False. (Normally a SCHEDULED row already carries
        # False; seeding True pins the reset site directly.)
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        Match.objects.filter(pk=match.pk).update(home_confirmed=True, away_confirmed=True)
        match.refresh_from_db()
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {"home_goals": 2, "away_goals": 0, "version": match.version},
        )
        assert response.status_code == 200
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
        assert match.home_confirmed is False
        assert match.away_confirmed is False

    def test_writes_auditlog_entry(self, client):
        # Audit-parity contract between /edit/ and the JSON endpoint: both
        # write paths must emit a LogEntry with the right actor/action and
        # at least the user-visible result fields (status + the goals the
        # user actually entered) in the diff. We deliberately do NOT pin
        # version / updated_at — those are bookkeeping side effects that
        # change shape if the audit-field list is ever reordered.
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        ct = ContentType.objects.get_for_model(Match)
        before = LogEntry.objects.filter(content_type=ct, object_pk=str(match.pk)).count()

        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        _post_json(client, url, {"home_goals": 1, "away_goals": 0, "version": match.version})
        entries = LogEntry.objects.filter(content_type=ct, object_pk=str(match.pk)).order_by(
            "-timestamp"
        )
        assert entries.count() == before + 1
        entry = entries.first()
        assert entry.action == LogEntry.Action.UPDATE
        assert entry.actor == editor
        for field in ("status", "home_goals", "away_goals"):
            assert field in entry.changes_dict


class TestJSONShadowValidation:
    def test_unresolved_placeholder_returns_422(self, client):
        # A scheduled match without resolved teams must not be writable
        # via the JSON endpoint, even with the right version.
        tournament, match = _tournament_with_match()
        Match.objects.filter(pk=match.pk).update(home_team=None, away_team=None)
        match.refresh_from_db()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 1, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 422
        body = response.json()
        assert body["reason"] == "invalid"
        assert "__all__" in body["errors"]

    def test_single_elim_tie_rejected(self, client):
        # Model invariant: SE matches must not end in a tie. /edit/ enforces
        # this via shadow validation; the JSON endpoint must too.
        from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
        from soccer.models import STAGE_TYPE_SINGLE_ELIM
        from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage)
        match = MatchFactory(
            stage=stage,
            home_team=TeamFactory(league=league),
            away_team=TeamFactory(league=league),
            status=Match.Status.SCHEDULED,
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 2, "away_goals": 2, "version": match.version}
        )
        assert response.status_code == 422
        body = response.json()
        assert body["reason"] == "invalid"
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED


class TestJSONInputHardening:
    @pytest.mark.parametrize(
        "value",
        [True, False, 1.5, "1.5", "1e3", " 1 ", "+1", "-1"],
    )
    def test_rejects_non_integer_goals(self, client, value):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {"home_goals": value, "away_goals": 0, "version": match.version},
        )
        assert response.status_code == 422, value
        assert "home_goals" in response.json()["errors"]
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    def test_rejects_oversized_goals(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {"home_goals": 2_147_483_648, "away_goals": 0, "version": match.version},
        )
        assert response.status_code == 422
        assert "home_goals" in response.json()["errors"]

    def test_rejects_nul_byte_in_comment(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {
                "home_goals": 1,
                "away_goals": 0,
                "version": match.version,
                "comment": "before\x00after",
            },
        )
        assert response.status_code == 422
        assert "comment" in response.json()["errors"]
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    @pytest.mark.parametrize("value", [False, 0, [], {}])
    def test_rejects_non_string_comment(self, client, value):
        # `body.get("comment") or ""` would silently coerce False/0/[] to ""
        # (the truthy-or idiom hides falsy non-strings); ensure those land
        # as 422 like other type errors instead of saving as empty.
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {
                "home_goals": 1,
                "away_goals": 0,
                "version": match.version,
                "comment": value,
            },
        )
        assert response.status_code == 422, value
        assert "comment" in response.json()["errors"]


class TestJSONConflict:
    def test_stale_version_while_scheduled_returns_409_conflict(self, client):
        # Build a same-status, version-bumped state by hand so we exercise
        # the CAS-version-mismatch path specifically. (A naive "submit twice"
        # second submit lands on a COMPLETED row and is correctly refused
        # as terminal, not conflict — see TestJSONShadowValidation.)
        tournament, match = _tournament_with_match()
        original_version = match.version
        Match.objects.filter(pk=match.pk).update(version=original_version + 1)
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client,
            url,
            {"home_goals": 5, "away_goals": 5, "version": original_version},
        )
        assert response.status_code == 409
        body = response.json()
        assert body["ok"] is False
        assert body["reason"] == "conflict"
        assert body["edit_url"].endswith(f"/matches/{quote(match.code, safe=_URL_SAFE)}/edit/")
        assert body["current"]["version"] == original_version + 1
        # Row state untouched.
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED
        assert match.home_goals is None
        assert match.away_goals is None


class TestJSONTerminal:
    def test_cancelled_match_returns_409_terminal(self, client):
        tournament, match = _tournament_with_match()
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 1, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 409
        body = response.json()
        assert body["ok"] is False
        assert body["reason"] == "terminal"
        assert body["edit_url"].endswith(f"/matches/{quote(match.code, safe=_URL_SAFE)}/edit/")

    @pytest.mark.parametrize(
        "completed_status",
        [Match.Status.COMPLETED, Match.Status.FORFEITED],
    )
    def test_already_completed_or_forfeited_returns_409(self, client, completed_status):
        # The grid only renders status=SCHEDULED rows, but the JSON URL is
        # reachable directly. Anything past the SCHEDULED state must be
        # refused — corrections go through /edit/'s richer UX.
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        Match.objects.filter(pk=match.pk).update(
            status=completed_status,
            home_goals=1,
            away_goals=1,
            reported_by=editor,
        )
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 5, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 409
        assert response.json()["reason"] == "terminal"
        match.refresh_from_db()
        assert match.home_goals == 1  # unchanged


class TestJSONInvalid:
    @pytest.mark.parametrize(
        "body,expected_field",
        [
            ({"home_goals": -1, "away_goals": 0, "version": 0}, "home_goals"),
            ({"home_goals": 0, "away_goals": "x", "version": 0}, "away_goals"),
            ({"home_goals": 0, "away_goals": 0}, "version"),
            ({"home_goals": None, "away_goals": 0, "version": 0}, "home_goals"),
        ],
    )
    def test_invalid_input_returns_422(self, client, body, expected_field):
        tournament, match = _tournament_with_match()
        body = dict(body)
        # Patch "version" to the real value where the case provides one so
        # the test isolates the specific field we care about.
        if body.get("version") == 0 and "version" in body:
            body["version"] = match.version
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(client, url, body)
        assert response.status_code == 422
        payload = response.json()
        assert payload["ok"] is False
        assert payload["reason"] == "invalid"
        assert expected_field in payload["errors"]

    def test_malformed_json_returns_422(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.post(url, data="not json", content_type="application/json")
        assert response.status_code == 422
        assert response.json()["reason"] == "invalid"


class TestJSONPropagation:
    def test_propagation_failure_still_commits(self, client, monkeypatch):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)

        def _boom(*args, **kwargs):
            raise RuntimeError("downstream exploded")

        import soccer.services.match_writes as writes_module

        monkeypatch.setattr(writes_module, "resolve_downstream_placeholders", _boom)

        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 2, "away_goals": 2, "version": match.version}
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["propagation_failed"] is True
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED


class TestJSONPermissions:
    def test_anonymous_public_redirects_to_login(self, client):
        tournament, match = _tournament_with_match(public=True)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 0, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 302

    def test_anonymous_private_404s(self, client):
        tournament, match = _tournament_with_match(public=False)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 0, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 404

    def test_member_not_editor_forbidden(self, client):
        tournament, match = _tournament_with_match(public=True)
        non_member = UserFactory()
        client.force_login(non_member)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = _post_json(
            client, url, {"home_goals": 0, "away_goals": 0, "version": match.version}
        )
        assert response.status_code == 403

    def test_csrf_required(self):
        # CSRF middleware contract: a same-origin POST without
        # X-CSRFToken (the JS module's normal header) must be rejected.
        from django.test import Client

        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        enforce_client = Client(enforce_csrf_checks=True)
        enforce_client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = enforce_client.post(
            url,
            data=_json.dumps({"home_goals": 1, "away_goals": 0, "version": match.version}),
            content_type="application/json",
        )
        assert response.status_code == 403


class TestEndpointBulkSubmit:
    # Server-side coverage for the rapid-entry loop the JS module drives in
    # the browser. The JS focus / Enter / ghost-list flow itself is verified
    # by manual QA (see the PR description) — these tests only assert the
    # endpoint happily handles a back-to-back run with no shared state
    # bleeding between rows.
    def test_ten_sequential_submits_succeed(self, client):
        tournament, first = _tournament_with_match()
        league = first.stage.league
        stage = first.stage
        matches = [first] + [
            MatchFactory(
                stage=stage,
                home_team=TeamFactory(league=league),
                away_team=TeamFactory(league=league),
                status=Match.Status.SCHEDULED,
            )
            for _ in range(9)
        ]
        editor = _editor(tournament)
        client.force_login(editor)
        for m in matches:
            url = reverse(
                "soccer:match_result_json",
                kwargs={"slug": tournament.slug, "code": m.code},
            )
            r = _post_json(client, url, {"home_goals": 1, "away_goals": 0, "version": m.version})
            assert r.status_code == 200, (m.code, r.status_code, r.content)
            assert r.json()["ok"] is True

        for m in matches:
            m.refresh_from_db()
            assert m.status == Match.Status.COMPLETED
            assert m.home_goals == 1
            assert m.away_goals == 0

    def test_grid_hides_matches_after_completion(self, client):
        tournament, match = _tournament_with_match()
        # Pin scheduled_start to today so default date=today keeps it visible.
        today = _today_in(tournament)
        Match.objects.filter(pk=match.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(today, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        grid_url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        pre = client.get(grid_url)
        assert match.code.encode() in pre.content

        json_url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        _post_json(
            client,
            json_url,
            {"home_goals": 2, "away_goals": 1, "version": match.version},
        )
        post = client.get(grid_url)
        assert match.code.encode() not in post.content


class TestCommitMatchResultCasStageLock:
    """Regression: commit_match_result_cas must take a per-Stage SFU.

    Without the lock, a concurrent unfreeze POST can wipe the row between
    the CAS and the editor's "Saved" response, producing silent data loss.
    With the lock, unfreeze-first serialisation drives the CAS to a miss
    (0 rows updated → returns False → 409 to editor) rather than silently
    destroying the editor's write.
    """

    def test_commit_match_result_cas_takes_stage_lock(self, monkeypatch):
        from django.db.models import F

        from core.models import Stage
        from soccer.services.match_writes import commit_match_result_cas

        tournament, match = _tournament_with_match()
        editor = _editor(tournament)

        calls = []
        original_sfu = Stage.objects.select_for_update

        def _capture_sfu(*args, **kwargs):
            calls.append(True)
            return original_sfu(*args, **kwargs)

        monkeypatch.setattr(Stage.objects, "select_for_update", _capture_sfu)

        payload = {
            "status": Match.Status.COMPLETED,
            "home_goals": 2,
            "away_goals": 1,
            "home_points": tournament.points_win,
            "away_points": 0,
            "comment": "",
            "reported_by": editor,
            "reported_at": _tz.now(),
            "version": F("version") + 1,
            "updated_at": _tz.now(),
        }

        ok = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=match.version,
            actor=editor,
        )

        assert ok is True
        assert calls, (
            "commit_match_result_cas must call Stage.objects.select_for_update() "
            "to serialise with stage-level destructive operations (unfreeze, etc.)."
        )
