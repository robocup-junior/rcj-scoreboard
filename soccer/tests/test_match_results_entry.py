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
    return _tz.now().astimezone(_tz.get_current_timezone()).date()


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
        today = _tz.now().astimezone(_tz.get_current_timezone()).date()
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
        today = _tz.now().astimezone(_tz.get_current_timezone()).date()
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

    def test_default_date_is_today(self, client):
        tournament, a = _tournament_with_match()
        today = _today_in(tournament)
        other = today + _dt.timedelta(days=3)
        Match.objects.filter(pk=a.pk).update(
            scheduled_start=_tz.make_aware(_dt.datetime.combine(other, _dt.time(10, 0))),
        )
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
        response = client.get(url)
        # `a` is not today → excluded by the default filter.
        assert a.code.encode() not in response.content

    def test_date_all_bypasses_default(self, client):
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


class TestJSONConflict:
    def test_stale_version_returns_409(self, client):
        tournament, match = _tournament_with_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_result_json",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        # First submit commits and bumps version.
        _post_json(client, url, {"home_goals": 1, "away_goals": 0, "version": match.version})
        # Second submit reuses the stale version.
        response = _post_json(
            client,
            url,
            {"home_goals": 5, "away_goals": 5, "version": match.version},
        )
        assert response.status_code == 409
        body = response.json()
        assert body["ok"] is False
        assert body["reason"] == "conflict"
        assert body["edit_url"].endswith(f"/matches/{quote(match.code, safe=_URL_SAFE)}/edit/")
        assert body["current"]["version"] == match.version + 1
        # Refusal did not change the DB.
        match.refresh_from_db()
        assert match.home_goals == 1
        assert match.away_goals == 0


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

        import soccer.views as views_module

        monkeypatch.setattr(views_module, "resolve_downstream_placeholders", _boom)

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


class TestResultsEntryJS:
    def test_js_wires_expected_events(self):
        from pathlib import Path

        path = Path("static/js/match_results_entry.js")
        src = path.read_text(encoding="utf-8")
        # Submit interception.
        assert 'addEventListener("submit"' in src
        # CSRF header from cookie.
        assert "X-CSRFToken" in src
        assert "csrftoken" in src
        # 60-second ghost timer.
        assert "60000" in src
        # Enter-submits shortcut.
        assert 'key === "Enter"' in src or "'Enter'" in src
        # Focus next row.
        assert ".focus(" in src

    def test_csrf_required(self):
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


class TestRapidEntryIntegration:
    def test_ten_rows_in_sequence(self, client):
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
