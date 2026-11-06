"""Results-entry grid and its per-row JSON submit endpoint."""

import datetime as dt
import json
import zoneinfo
from html.parser import HTMLParser

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import Stage
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.services.match_writes import (
    commit_match_result_cas,
    completion_payload,
    resolve_downstream_placeholders_best_effort,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

VERSION = object()  # placeholder replaced by the match's real version


def _today(tournament):
    return timezone.now().astimezone(zoneinfo.ZoneInfo(tournament.timezone)).date()


def _at(tournament, day, hour=10):
    return dt.datetime.combine(day, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(tournament.timezone))


def _grid_url(tournament):
    return reverse("soccer:results_entry", kwargs={"slug": tournament.slug})


def _json_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_result_json", kwargs={"slug": slug, "number": match.number})


def _edit_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_edit", kwargs={"slug": slug, "number": match.number})


def _post(client, match, body):
    return client.post(_json_url(match), data=json.dumps(body), content_type="application/json")


def _score(match, home=1, away=0, **extra):
    return {"home_goals": home, "away_goals": away, "version": match.version, **extra}


def _update(match, **fields):
    """Test data the audit guard should not expect a log entry for."""
    with unlogged_writes("test data: a match in the state under test"):
        Match.objects.filter(pk=match.pk).update(**fields)


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def test_grid_lists_every_playable_match(scorer_client, tournament, stage, match):
    completed = MatchFactory(stage=stage)
    _update(completed, status=Match.Status.COMPLETED, home_goals=3, away_goals=1)
    forfeited = MatchFactory(stage=stage)
    _update(forfeited, status=Match.Status.FORFEITED)
    cancelled = MatchFactory(stage=stage)
    _update(cancelled, status=Match.Status.CANCELLED)
    bye = MatchFactory(stage=stage)
    _update(bye, is_bye=True, status=Match.Status.COMPLETED)

    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert match.code in content
    assert f'data-submit-url="{_json_url(match)}"' in content
    assert 'name="version"' in content
    assert completed.code in content and forfeited.code in content
    assert f'href="{_edit_url(completed)}"' in content
    assert "3\u20131" in content
    assert "Completed" in content and "Forfeited" in content
    assert cancelled.code not in content
    assert bye.code not in content
    # Only the unscored row is a form; the scored ones carry no submit URL.
    assert f'data-submit-url="{_json_url(completed)}"' not in content
    jump = reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})
    assert f'action="{jump}"' in content
    assert 'name="code"' in content


def test_grid_rows_have_their_state_in_text(scorer_client, tournament, stage, match):
    scored = MatchFactory(stage=stage)
    _update(scored, status=Match.Status.COMPLETED, home_goals=0, away_goals=0)
    waiting = MatchFactory(stage=stage)
    _update(waiting, home_team=None, away_team=None)

    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert content.count("To score") == 1
    assert 'class="mre-row is-unscored"' in content
    assert "Waiting for teams" in content
    assert f'data-code="{scored.code}"' in content and f'data-code="{waiting.code}"' in content
    # Only the enterable row gets a referee-app form.
    assert f'id="refapp-{match.code}"' in content
    assert f'id="refapp-{scored.code}"' not in content
    assert f'id="refapp-{waiting.code}"' not in content


def test_grid_unscored_toggle_hides_scored_rows_but_not_the_counts(
    scorer_client, tournament, stage, match
):
    scored = MatchFactory(stage=stage)
    _update(scored, status=Match.Status.COMPLETED, home_goals=2, away_goals=2)

    everything = scorer_client.get(_grid_url(tournament)).content.decode()
    only = scorer_client.get(_grid_url(tournament), {"unscored": "1"}).content.decode()

    assert scored.code in everything and scored.code not in only
    assert match.code in only
    counter, _ = _counter(scorer_client, tournament)
    assert (counter["data-remaining"], counter["data-total"]) == ("1", "2")
    only_counter, _ = _counter(scorer_client, tournament, {"unscored": "1"})
    assert (only_counter["data-remaining"], only_counter["data-total"]) == ("1", "2")
    toggle = next(
        a
        for t, a in _grid_tags(scorer_client, tournament, {"unscored": "1"})
        if a.get("name") == "unscored"
    )
    assert "checked" in toggle
    assert "1 of 2 left to score" in only


def test_grid_unscored_toggle_has_a_label_and_auto_submits(scorer_client, tournament, match):
    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert "Only unscored" in content
    assert "data-auto-submit" in content
    assert "js/auto-submit.js" in content


def test_grid_all_scored_with_the_toggle_on_offers_show_all(scorer_client, tournament, stage):
    for _ in range(3):
        m = MatchFactory(stage=stage)
        _update(m, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)

    response = scorer_client.get(
        _grid_url(tournament), {"unscored": "1", "league": stage.league.abbrev}
    )
    content = response.content.decode()

    assert "All 3 matches here are scored" in content
    assert 'href="?league=' + stage.league.abbrev + '"' in content
    assert "All scored" in content  # the counter


def test_grid_with_nothing_in_the_filter_says_so(scorer_client, tournament, match):
    content = scorer_client.get(_grid_url(tournament), {"league": "NOPE"}).content.decode()

    assert "No matches match these filters" in content
    assert "are scored" not in content


def test_grid_next_match_day_looks_at_scored_matches_too(scorer_client, tournament, stage):
    later = _today(tournament) + dt.timedelta(5)
    m = MatchFactory(stage=stage, scheduled_start=_at(tournament, later))
    _update(m, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)

    content = scorer_client.get(_grid_url(tournament), {"date": _today(tournament).isoformat()})

    assert f"?date={later.isoformat()}" in content.content.decode()


def test_grid_order_is_stable_across_a_save(scorer_client, tournament, stage):
    start = _at(tournament, _today(tournament))
    matches = [MatchFactory(stage=stage, scheduled_start=start) for _ in range(4)]

    def order():
        content = scorer_client.get(_grid_url(tournament)).content.decode()
        return sorted(matches, key=lambda m: content.index(f'data-code="{m.code}"'))

    before = order()
    assert _post(scorer_client, matches[2], _score(matches[2])).json()["ok"] is True
    assert order() == before


@pytest.fixture
def filter_rows(tournament, league, stage):
    today = _today(tournament)
    field = FieldFactory(tournament=tournament)
    other_stage = StageFactory(league=LeagueFactory(tournament=tournament, abbrev="OTHER"))
    return {
        "today_field": MatchFactory(
            stage=stage, field=field, scheduled_start=_at(tournament, today)
        ),
        "other_league": MatchFactory(stage=other_stage, scheduled_start=_at(tournament, today, 11)),
        "later": MatchFactory(
            stage=stage, scheduled_start=_at(tournament, today + dt.timedelta(3))
        ),
        "field": field,
        "today": today,
    }


ALL_ROWS = {"today_field", "other_league", "later"}


@pytest.mark.parametrize(
    "params,visible",
    [
        ({}, ALL_ROWS),
        ({"date": "all"}, ALL_ROWS),
        ({"date": "bogus"}, ALL_ROWS),
        ({"league": "IR", "date": "all"}, {"today_field", "later"}),
        ({"field": "FIELD", "date": "all"}, {"today_field"}),
        ({"field": "²", "date": "all"}, ALL_ROWS),
        ({"field": "abc", "date": "all"}, ALL_ROWS),
        ({"date": "TODAY"}, {"today_field", "other_league"}),
    ],
)
def test_grid_filters(scorer_client, tournament, filter_rows, params, visible):
    substitutions = {"FIELD": filter_rows["field"].id, "TODAY": filter_rows["today"].isoformat()}
    params = {key: substitutions.get(value, value) for key, value in params.items()}

    response = scorer_client.get(_grid_url(tournament), params)

    assert response.status_code == 200
    for name in ALL_ROWS:
        assert (filter_rows[name].code.encode() in response.content) == (name in visible), name


def test_date_filter_uses_tournament_timezone(scorer_client, tournament, stage):
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])
    # 22:00 UTC on the 22nd is 07:00 on the 23rd in Tokyo.
    match = MatchFactory(stage=stage, scheduled_start=dt.datetime(2026, 4, 22, 22, tzinfo=dt.UTC))

    local_day = scorer_client.get(_grid_url(tournament), {"date": "2026-04-23"})
    utc_day = scorer_client.get(_grid_url(tournament), {"date": "2026-04-22"})

    assert match.code.encode() in local_day.content
    assert match.code.encode() not in utc_day.content


def test_invalid_tournament_timezone_falls_back_to_utc(scorer_client, tournament, stage):
    with unlogged_writes("test data: a timezone save() would refuse"):
        type(tournament).objects.filter(pk=tournament.pk).update(timezone="Not/A/Real/Zone")
    utc_today = timezone.now().astimezone(dt.UTC).date()
    today_match = MatchFactory(
        stage=stage, scheduled_start=dt.datetime.combine(utc_today, dt.time(12), tzinfo=dt.UTC)
    )
    tomorrow_match = MatchFactory(
        stage=stage,
        scheduled_start=dt.datetime.combine(
            utc_today + dt.timedelta(1), dt.time(12), tzinfo=dt.UTC
        ),
    )

    unfiltered = scorer_client.get(_grid_url(tournament))
    filtered = scorer_client.get(_grid_url(tournament), {"date": utc_today.isoformat()})

    assert unfiltered.status_code == filtered.status_code == 200
    assert today_match.code.encode() in unfiltered.content
    assert tomorrow_match.code.encode() in unfiltered.content
    assert today_match.code.encode() in filtered.content
    assert tomorrow_match.code.encode() not in filtered.content


def test_json_completes_match(scorer_client, scorer, match):
    # A hand-entered result clears any earlier referee-app confirmation.
    _update(match, home_confirmed=True, away_confirmed=True)
    match.refresh_from_db()
    old_version = match.version

    response = _post(scorer_client, match, _score(match, 3, 1))

    assert response.status_code == 200
    match.refresh_from_db()
    assert response.json() == {
        "ok": True,
        "code": match.code,
        "home_goals": 3,
        "away_goals": 1,
        "home_points": match.home_points,
        "away_points": match.away_points,
        "version": old_version + 1,
        "propagation_failed": False,
        "unlocked": [],
    }
    assert match.status == Match.Status.COMPLETED
    assert (match.home_goals, match.away_goals) == (3, 1)
    assert match.reported_by == scorer
    assert match.reported_at is not None
    assert (match.home_confirmed, match.away_confirmed) == (False, False)
    entry = LogEntry.objects.get_for_object(match).latest("timestamp")
    assert entry.action == LogEntry.Action.UPDATE
    assert entry.actor == scorer
    assert {"status", "home_goals", "away_goals"} <= set(entry.changes_dict)


@pytest.mark.parametrize(
    "body,field",
    [
        *[
            ({"home_goals": bad, "away_goals": 0, "version": VERSION}, "home_goals")
            for bad in [True, False, 1.5, "1.5", "1e3", " 1 ", "+1", "-1", -1, None, 2**31]
        ],
        ({"home_goals": 0, "away_goals": "x", "version": VERSION}, "away_goals"),
        ({"home_goals": 0, "away_goals": 0}, "version"),
        *[
            ({"home_goals": 1, "away_goals": 0, "version": VERSION, "comment": bad}, "comment")
            for bad in ["before\x00after", False, 0, [], {}]
        ],
    ],
)
def test_json_invalid_input_is_422(scorer_client, match, body, field):
    body = {key: match.version if value is VERSION else value for key, value in body.items()}

    response = _post(scorer_client, match, body)

    assert response.status_code == 422
    payload = response.json()
    assert payload["ok"] is False
    assert payload["reason"] == "invalid"
    assert field in payload["errors"]
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def test_json_malformed_body_is_422(scorer_client, match):
    response = scorer_client.post(
        _json_url(match), data="not json", content_type="application/json"
    )
    assert response.status_code == 422
    assert response.json()["reason"] == "invalid"


def test_json_unresolved_placeholder_is_422(scorer_client, match):
    with unlogged_writes("test data: unresolved placeholder teams"):
        Match.objects.filter(pk=match.pk).update(home_team=None, away_team=None)
    response = _post(scorer_client, match, _score(match))
    assert response.status_code == 422
    assert response.json()["errors"] == {"__all__": ["match has unresolved placeholders"]}


def test_json_single_elim_tie_fails_shadow_validation(scorer_client, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage)
    match = MatchFactory(stage=stage)

    response = _post(scorer_client, match, _score(match, 2, 2))

    assert response.status_code == 422
    assert response.json()["reason"] == "invalid"
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def test_json_stale_version_is_409_conflict(scorer_client, match):
    stale = match.version
    _update(match, version=stale + 1)

    response = _post(scorer_client, match, {"home_goals": 5, "away_goals": 5, "version": stale})

    assert response.status_code == 409
    assert response.json() == {
        "ok": False,
        "reason": "conflict",
        "edit_url": _edit_url(match),
        "current": {
            "status": "scheduled",
            "home_goals": None,
            "away_goals": None,
            "version": stale + 1,
        },
    }
    match.refresh_from_db()
    assert (match.status, match.home_goals) == (Match.Status.SCHEDULED, None)


@pytest.mark.parametrize(
    "status", [Match.Status.CANCELLED, Match.Status.COMPLETED, Match.Status.FORFEITED]
)
def test_json_non_scheduled_is_409_terminal(scorer_client, match, status):
    with unlogged_writes("test data: a match that is no longer scheduled"):
        Match.objects.filter(pk=match.pk).update(status=status, home_goals=1, away_goals=1)

    response = _post(scorer_client, match, _score(match, 5, 0))

    assert response.status_code == 409
    assert response.json() == {"ok": False, "reason": "terminal", "edit_url": _edit_url(match)}
    match.refresh_from_db()
    assert match.home_goals == 1


def test_json_propagation_failure_still_commits(scorer_client, match, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("downstream exploded")

    monkeypatch.setattr("soccer.services.match_writes.resolve_downstream_placeholders", boom)

    response = _post(scorer_client, match, _score(match, 2, 2))

    assert response.status_code == 200
    assert response.json()["propagation_failed"] is True
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def test_json_draw_in_round_robin_reports_no_propagation_failure(scorer_client, match, caplog):
    # A 1:1 draw feeds no placeholder, so there is no winner to resolve and nothing failed.
    response = _post(scorer_client, match, _score(match, 1, 1))

    assert response.status_code == 200
    assert response.json()["propagation_failed"] is False
    assert "no winner could be determined" not in caplog.text
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def test_draw_that_feeds_a_placeholder_still_fails_with_a_specific_reason(scorer, match, caplog):
    # Validation stops a knockout draw at save(); this is the bulk-update shape.
    with unlogged_writes("test data: a completed drawn match set up directly"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED, home_goals=1, away_goals=1
        )
    match.refresh_from_db()
    MatchFactory(stage=match.stage, home_placeholder=f"Winner of {match.code}")

    ok = resolve_downstream_placeholders_best_effort(
        match, actor=scorer, expected_feeder_version=match.version
    )

    assert ok is False
    assert "no winner could be determined" in caplog.text
    assert "depend on it" in caplog.text


def test_json_requires_csrf(scorer, match):
    client = Client(enforce_csrf_checks=True)
    client.force_login(scorer)
    assert _post(client, match, _score(match)).status_code == 403


def test_sequential_submits_keep_their_rows_listed(scorer_client, tournament, stage):
    matches = [MatchFactory(stage=stage) for _ in range(3)]
    assert all(m.code.encode() in scorer_client.get(_grid_url(tournament)).content for m in matches)

    for m in matches:
        assert _post(scorer_client, m, _score(m)).json()["ok"] is True

    grid = scorer_client.get(_grid_url(tournament)).content
    for m in matches:
        m.refresh_from_db()
        assert (m.status, m.home_goals, m.away_goals) == (Match.Status.COMPLETED, 1, 0)
        assert f'data-code="{m.code}"'.encode() in grid
        assert f'data-submit-url="{_json_url(m)}"'.encode() not in grid  # now read-only


class _Tags(HTMLParser):
    """Start tags as ``(tag, attrs)``, in document order."""

    def __init__(self, content):
        super().__init__()
        self.tags = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def _grid_tags(client, tournament, params=None):
    return _Tags(client.get(_grid_url(tournament), params or {}).content.decode()).tags


def test_grid_steppers_are_out_of_the_tab_order(scorer_client, tournament, match):
    tags = _grid_tags(scorer_client, tournament)

    steppers = [a for t, a in tags if t == "button" and "js-stepper" in a.get("class", "")]
    assert len(steppers) == 4  # -/+ for home and away
    assert all(a.get("tabindex") == "-1" for a in steppers)
    # Tab goes home score -> away score -> Save, so those stay focusable in that order.
    focusable = [
        a
        for t, a in tags
        if t in ("input", "button", "a", "select", "textarea")
        and a.get("type") != "hidden"
        and a.get("tabindex") != "-1"
        and "disabled" not in a
    ]
    first = next(i for i, a in enumerate(focusable) if a.get("type") == "number")
    last = next(i for i, a in enumerate(focusable) if "mre-save" in a.get("class", ""))
    in_row = [a.get("name") or a.get("class") for a in focusable[first : last + 1]]
    assert in_row == ["home_goals", "away_goals", "btn btn-primary mre-save"]


def _counter(client, tournament, params=None):
    """``(attrs, html)``: the counter pill's attributes (None without one) and the page."""
    html = client.get(_grid_url(tournament), params or {}).content.decode()
    tags = _Tags(html).tags
    return next((a for t, a in tags if a.get("id") == "mre-remaining"), None), html


def test_grid_counter_carries_the_counts_the_js_decrements(scorer_client, tournament, stage):
    MatchFactory(stage=stage)
    MatchFactory(stage=stage)
    placeholder = MatchFactory(stage=stage)
    with unlogged_writes("test data: a match still waiting for its teams"):
        Match.objects.filter(pk=placeholder.pk).update(home_team=None, away_team=None)

    counter, html = _counter(scorer_client, tournament)

    assert counter["data-remaining"] == "2"
    assert counter["data-total"] == "3"
    assert counter["role"] == "status"  # the live update is announced
    assert "warn" in counter["class"].split()
    assert "2 of 3 left to score" in html


def test_grid_counter_reads_all_scored_with_only_placeholder_rows(scorer_client, tournament, match):
    with unlogged_writes("test data: a match still waiting for its teams"):
        Match.objects.filter(pk=match.pk).update(home_team=None, away_team=None)

    counter, html = _counter(scorer_client, tournament)

    assert (counter["data-remaining"], counter["data-total"]) == ("0", "1")
    assert "ok" in counter["class"].split()
    assert "All scored" in html


def test_grid_without_rows_has_no_counter(scorer_client, tournament):
    assert _counter(scorer_client, tournament)[0] is None


def test_commit_cas_takes_stage_lock(scorer, match, monkeypatch):
    # Serialises with stage unfreeze so it cannot wipe the row mid-save.
    calls = []
    original = Stage.objects.select_for_update

    def capture(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(Stage.objects, "select_for_update", capture)
    payload = completion_payload(match, 2, 1, "", scorer)

    assert commit_match_result_cas(
        match=match, payload=payload, submitted_version=match.version, actor=scorer
    )
    assert calls


# Top-bar "Jump to…" box: a GET to the same resolver the grid's jump field POSTs to.


def _jump_url(tournament):
    return reverse("soccer:dashboard_jump_to_match", kwargs={"slug": tournament.slug})


def _jump(client, tournament, **params):
    return client.get(_jump_url(tournament), params)


def _message_texts(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


def test_jump_get_access(client_for, tournament, match):
    url = f"{_jump_url(tournament)}?code={match.code}"
    assert_access(client_for, url, anon=404, viewer=403, scorer=302, host=302)
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    assert_access(client_for, url, anon="login", viewer=403, scorer=302)


def test_jump_get_known_code_opens_match(scorer_client, tournament, match):
    response = _jump(scorer_client, tournament, code=f"  {match.code} ", next="/elsewhere/")

    assert response.status_code == 302
    assert response["Location"] == _edit_url(match)


@pytest.mark.parametrize(
    "code,message",
    [
        ("NOPE#1:01", "No match with code 'NOPE#1:01' in this tournament."),
        ("   ", "Enter a match code."),
    ],
)
def test_jump_get_miss_returns_to_next_with_message(scorer_client, tournament, code, message):
    back = f"/t/{tournament.slug}/"
    response = _jump(scorer_client, tournament, code=code, next=back)

    assert response.status_code == 302
    assert response["Location"] == back
    assert _message_texts(response) == [message]


@pytest.mark.parametrize("params", [{}, {"next": "https://evil.example/"}])
def test_jump_get_miss_without_safe_next_falls_back_to_grid(scorer_client, tournament, params):
    response = _jump(scorer_client, tournament, code="NOPE#1:01", **params)

    assert response["Location"] == _grid_url(tournament)


def test_jump_get_ignores_other_tournaments_matches(scorer_client, tournament):
    foreign = MatchFactory()

    response = _jump(scorer_client, tournament, code=foreign.code)

    assert response["Location"] == _grid_url(tournament)
    assert _message_texts(response) == [f"No match with code {foreign.code!r} in this tournament."]


def test_jump_plain_number_opens_the_match_of_the_league_it_is_typed_in(
    scorer_client, tournament, stage
):
    """A bare sequence number is read in the league the grid is filtered to."""
    ir_match = MatchFactory(stage=stage, sequence=12)
    other = LeagueFactory(tournament=tournament, abbrev="OTHER")
    MatchFactory(stage=StageFactory(league=other), sequence=12)

    response = _jump(scorer_client, tournament, code="12", league="IR")

    assert response["Location"] == _edit_url(ir_match)


def test_jump_plain_number_is_refused_when_it_fits_several_matches(
    scorer_client, tournament, stage
):
    """Without a league in context, the same number is in two leagues: ask for the full code."""
    MatchFactory(stage=stage, sequence=12)
    other = LeagueFactory(tournament=tournament, abbrev="OTHER")
    MatchFactory(stage=StageFactory(league=other), sequence=12)

    response = _jump(scorer_client, tournament, code="12")

    assert response["Location"] == _grid_url(tournament)
    [message] = _message_texts(response)
    assert message.startswith("12 is the number of more than one match in this tournament.")


def test_jump_plain_number_with_no_match_says_so(scorer_client, tournament, stage):
    MatchFactory(stage=stage, sequence=3)

    response = _jump(scorer_client, tournament, code="99")

    assert _message_texts(response) == ["No match with code '99' in this tournament."]


def _topbar_of(response):
    return _topbar_of_content(response.content.decode())


def _topbar_of_content(content):
    return content.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]


def _topbar(client, url):
    return _topbar_of(client.get(url))


def test_topbar_jump_form_for_scorers_in_a_tournament(scorer_client, tournament):
    dashboard = f"/t/{tournament.slug}/"
    topbar = _topbar(scorer_client, dashboard)

    assert f'action="{_jump_url(tournament)}"' in topbar
    assert 'method="get"' in topbar
    assert 'name="code"' in topbar
    assert f'name="next" value="{dashboard}"' in topbar
    assert 'aria-label="Match code"' in topbar
    assert "coming soon" not in topbar


def test_topbar_jump_wires_the_ctrl_k_shortcut(scorer_client, tournament):
    # kbar.js focuses the input on Ctrl-K / Cmd-K and fills in the platform's hint.
    content = scorer_client.get(f"/t/{tournament.slug}/").content.decode()
    topbar = _topbar_of_content(content)

    assert "data-kbar-input" in topbar
    assert 'class="kbar-hint" data-kbar-hint hidden' in topbar
    assert "js/kbar.js" in content


def test_topbar_jump_skips_next_on_a_post_rendered_page(host_client, tournament, league):
    # A page re-rendered by a POST may sit on a POST-only URL; a miss goes to the grid.
    url = reverse(
        "tournament:field_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    response = host_client.post(url, {})
    topbar = _topbar_of(response)

    assert response.status_code == 400
    assert f'action="{_jump_url(tournament)}"' in topbar
    assert 'name="next"' not in topbar


def test_topbar_jump_hidden_outside_a_tournament(scorer_client, tournament):
    topbar = _topbar(scorer_client, "/")

    assert "kbar" not in topbar
    assert "Jump to" not in topbar


# ``viewer`` exercises the scorer gate; ``anon`` is a sanity check (never saw the box).
@pytest.mark.parametrize("role", ["viewer", "anon"])
def test_topbar_jump_hidden_for_non_scorers(client_for, public_tournament, role):
    topbar = _topbar(client_for(role), f"/t/{public_tournament.slug}/")

    assert "kbar" not in topbar
    assert _jump_url(public_tournament) not in topbar


def test_grid_has_the_topbar_box_and_its_own_field_and_both_open_the_popup(
    scorer_client, tournament
):
    # The top-bar box is hidden on phones, so the page keeps its own field. Both open the popup.
    topbar = _topbar(scorer_client, _grid_url(tournament))
    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert "kbar" in topbar
    assert "data-kbar-input" in topbar
    template = _entry_row_url(tournament, "__CODE__")
    assert f'data-popup-url="{template}"' in topbar
    assert content.count(f'data-popup-url="{template}"') == 2  # top-bar box + in-page field
    assert 'id="mre-jump-code"' in content


def test_js_locked_row_is_not_reenabled_by_release():
    # No JS runner: pin the contract that a 409-locked row stays locked.
    # lockRow() flags the row and release() must honour the flag, otherwise Save
    # re-enables and re-posts the stale version.
    from pathlib import Path

    from django.conf import settings

    src = (Path(settings.BASE_DIR) / "static/js/match_results_entry.js").read_text()
    lock_body = src.split("function lockRow", 1)[1].split("\n  }\n", 1)[0]
    release_body = src.split("function release()", 1)[1].split("\n    }\n", 1)[0]
    assert 'row.dataset.locked = "1"' in lock_body
    assert 'row.dataset.locked === "1"' in release_body
    assert release_body.index('dataset.locked === "1"') < release_body.index("disabled = false")


# Ctrl+K popup: the row fragment endpoint, the dialog in the base template and the JS contract.


def _entry_row_url(tournament, code):
    return reverse("soccer:match_entry_row", kwargs={"slug": tournament.slug, "ref": code})


def _row(client, match):
    return client.get(_entry_row_url(match.stage.league.tournament, match.code))


def test_entry_row_fragment_for_an_enterable_match(scorer_client, match):
    response = _row(scorer_client, match)
    content = response.content.decode()

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert "<html" not in content  # a fragment, not a page
    assert f'data-code="{match.code}"' in content
    assert f'data-submit-url="{_json_url(match)}"' in content
    assert 'name="home_goals"' in content and 'name="away_goals"' in content
    assert "To score" in content
    # Its referee-app form gets its own id: the page behind may carry the same row.
    assert f'id="popup-refapp-{match.code}"' in content
    assert f'form="popup-refapp-{match.code}"' in content
    assert f'id="refapp-{match.code}"' not in content


def test_entry_row_fragment_for_a_scored_match(scorer_client, match):
    _update(match, status=Match.Status.COMPLETED, home_goals=4, away_goals=2)

    content = _row(scorer_client, match).content.decode()

    assert "4\u20132" in content and "Completed" in content
    assert f'href="{_edit_url(match)}"' in content
    assert "data-submit-url" not in content
    assert 'name="home_goals"' not in content


def test_entry_row_fragment_for_a_match_waiting_for_teams(scorer_client, match):
    _update(
        match,
        home_team=None,
        away_team=None,
        home_placeholder="Winner A",
        away_placeholder="Winner B",
    )

    content = _row(scorer_client, match).content.decode()

    assert "Waiting for teams" in content and "Winner A" in content
    assert "data-submit-url" not in content


def test_entry_row_fragment_is_read_only_on_an_archived_tournament(
    scorer_client, tournament, match
):
    tournament.is_archived = True
    tournament.save(update_fields=["is_archived"])

    response = _row(scorer_client, match)
    content = response.content.decode()

    assert response.status_code == 200
    assert "Archived" in content
    assert "data-submit-url" not in content
    assert 'name="home_goals"' not in content
    assert "popup-refapp" not in content


def test_entry_row_fragment_404s_for_unknown_and_foreign_codes(scorer_client, tournament, match):
    from core.tests.factories import TournamentFactory

    foreign_stage = StageFactory(league=LeagueFactory(tournament=TournamentFactory()))
    foreign = MatchFactory(stage=foreign_stage)

    assert scorer_client.get(_entry_row_url(tournament, "NOPE#1:01")).status_code == 404
    assert scorer_client.get(_entry_row_url(tournament, foreign.code)).status_code == 404


def test_entry_row_fragment_access(client_for, match, tournament):
    url = _entry_row_url(tournament, match.code)
    assert_access(client_for, url, anon=404, viewer=403, scorer=200, host=200)
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    assert_access(client_for, url, anon="login", viewer=403, scorer=200)


def test_entry_row_fragment_is_get_only_and_writes_nothing(scorer_client, tournament, match):
    response = scorer_client.post(_entry_row_url(tournament, match.code))

    assert response.status_code == 405
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def test_popup_dialog_is_in_the_base_for_scorers_only(scorer_client, client_for, tournament):
    page = scorer_client.get(f"/t/{tournament.slug}/").content.decode()

    assert '<dialog id="match-popup"' in page
    assert 'aria-labelledby="match-popup-title"' in page
    assert 'id="match-popup-title"' in page
    # Tab order: the body (home, away, Save) comes before the close button.
    assert page.index('id="match-popup-body"') < page.index("data-popup-close")
    assert page.count("js/match_results_entry.js") == 1
    assert page.count("js/match_stepper.js") == 1
    viewer = client_for("viewer").get(f"/t/{tournament.slug}/")
    assert "match-popup" not in viewer.content.decode()


def test_grid_loads_the_row_scripts_once(scorer_client, tournament, match):
    content = scorer_client.get(_grid_url(tournament)).content.decode()

    assert content.count("js/match_results_entry.js") == 1
    assert content.count("js/match_stepper.js") == 1


def _static(name):
    from pathlib import Path

    from django.conf import settings

    return (Path(settings.BASE_DIR) / "static/js" / name).read_text()


def test_js_kbar_popup_contract():
    # No JS runner: pin the behaviour the manual headless check covers.
    src = _static("kbar.js")
    assert "showModal()" in src
    assert "res.status === 404" in src  # a miss is shown inline...
    assert "form.submit()" in src  # ...any other failure falls back to the plain form
    assert 'role", "alert"' in src or 'setAttribute("role", "alert")' in src
    assert "opener.focus()" in src  # Esc / close returns focus to the box
    assert "text/html" in src  # only HTML fragments are inserted
    assert 'dialog.addEventListener("close"' in src


def test_js_row_handlers_are_delegated_and_count_a_code_once():
    src = _static("match_results_entry.js")
    assert 'document.addEventListener("submit"' in src
    assert "countedCodes.has(code)" in src
    assert "markPageRowBehindPopup" in src
    assert "SCORED_ROW_SECONDS" not in src


# Matches made playable by a save ("unlocked"): the final gets its teams.


@pytest.fixture
def semis_and_final(stage):
    sf1 = MatchFactory(stage=stage)
    sf2 = MatchFactory(stage=stage)
    final = MatchFactory(
        stage=stage,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {sf1.code}",
        away_placeholder=f"Winner of {sf2.code}",
    )
    return sf1, sf2, final


def test_json_reports_the_final_unlocked_by_the_second_semi_only(scorer_client, semis_and_final):
    sf1, sf2, final = semis_and_final

    first = _post(scorer_client, sf1, _score(sf1, 2, 0)).json()
    second = _post(scorer_client, sf2, _score(sf2, 1, 0)).json()

    assert first["unlocked"] == []
    assert second["unlocked"] == [final.code]
    final.refresh_from_db()
    assert final.home_team_id and final.away_team_id


def test_json_unlocked_leaves_out_leagues_the_user_cannot_enter(
    scorer_client, semis_and_final, monkeypatch
):
    sf1, sf2, _final = semis_and_final
    _post(scorer_client, sf1, _score(sf1, 2, 0))
    monkeypatch.setattr(
        "soccer.views.results_entry.leagues_with",
        lambda *a, **k: type(sf1.stage.league).objects.none(),
    )

    body = _post(scorer_client, sf2, _score(sf2, 1, 0)).json()

    assert body["ok"] is True
    assert body["unlocked"] == []


def test_json_unlocked_is_empty_for_a_match_that_feeds_nothing(scorer_client, match):
    assert _post(scorer_client, match, _score(match, 1, 0)).json()["unlocked"] == []


def test_propagation_unlocked_argument_is_optional_and_filled_on_success(scorer, semis_and_final):
    sf1, sf2, final = semis_and_final
    for sf in (sf1, sf2):
        _update(sf, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        sf.refresh_from_db()
    resolve_downstream_placeholders_best_effort(
        sf1, actor=scorer, expected_feeder_version=sf1.version
    )
    unlocked = []

    assert resolve_downstream_placeholders_best_effort(
        sf2, actor=scorer, expected_feeder_version=sf2.version, unlocked=unlocked
    )
    assert unlocked == [final.code]
    # Re-running changes nothing, so nothing is unlocked again.
    again = []
    resolve_downstream_placeholders_best_effort(
        sf2, actor=scorer, expected_feeder_version=sf2.version, unlocked=again
    )
    assert again == []


def test_propagation_failure_reports_nothing_unlocked(scorer, semis_and_final, monkeypatch):
    sf1, _sf2, _final = semis_and_final
    _update(sf1, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
    sf1.refresh_from_db()

    def boom(*args, unlocked=None, **kwargs):
        unlocked.append("X")
        raise RuntimeError("x")

    monkeypatch.setattr("soccer.services.match_writes.resolve_downstream_placeholders", boom)
    unlocked = []

    assert not resolve_downstream_placeholders_best_effort(
        sf1, actor=scorer, expected_feeder_version=sf1.version, unlocked=unlocked
    )
    assert unlocked == []


def test_unlocked_final_row_becomes_enterable_in_the_fragment(scorer_client, semis_and_final):
    sf1, sf2, final = semis_and_final
    assert "Waiting for teams" in _row(scorer_client, final).content.decode()
    _post(scorer_client, sf1, _score(sf1, 2, 0))
    _post(scorer_client, sf2, _score(sf2, 1, 0))

    content = _row(scorer_client, final).content.decode()

    assert f'data-submit-url="{_json_url(final)}"' in content
    assert "To score" in content


def test_js_swaps_unlocked_rows_and_counts_them_once():
    # No JS runner: pin the contract the handler relies on.
    from pathlib import Path

    from django.conf import settings

    src = (Path(settings.BASE_DIR) / "static/js/match_results_entry.js").read_text()
    assert "unlockRows(body.unlocked)" in src
    unlock = src.split("function unlockRows", 1)[1].split("\n  }\n", 1)[0]
    assert "is-locked" in unlock  # only waiting rows are swapped; other codes are ignored
    assert 'matches("form.mre-row")) setRemaining(1)' in unlock


def test_json_stores_the_device_time_and_ignores_a_bad_one(scorer_client, scorer, match):
    stamp = "2026-11-03T14:05:09+01:00"
    assert _post(scorer_client, match, _score(match, device_submitted_at=stamp)).status_code == 200
    match.refresh_from_db()
    assert match.device_submitted_at == dt.datetime(2026, 11, 3, 13, 5, 9, tzinfo=dt.UTC)


def test_json_ignores_a_device_time_without_offset(scorer_client, scorer, match):
    body = _score(match, device_submitted_at="2026-11-03T14:05:09")
    assert _post(scorer_client, match, body).status_code == 200
    match.refresh_from_db()
    assert match.device_submitted_at is None
