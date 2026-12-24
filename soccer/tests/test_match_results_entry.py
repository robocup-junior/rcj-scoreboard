"""Results-entry grid and its per-row JSON submit endpoint."""

import datetime as dt
import zoneinfo
from html.parser import HTMLParser

import pytest
from auditlog.models import LogEntry
from django.http import QueryDict
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import Stage
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.services.match_writes import (
    commit_match_result_cas,
    completion_payload,
    parse_confirmed,
    resolve_downstream_placeholders_best_effort,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from soccer.tests.match_results_entry_helpers import (
    _edit_url,
    _grid_url,
    _json_url,
    _post,
    _score,
    _update,
)
from soccer.tests.match_results_entry_helpers import match as match
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet, patched
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


VERSION = object()  # placeholder replaced by the match's real version


def _today(tournament):
    return timezone.now().astimezone(zoneinfo.ZoneInfo(tournament.timezone)).date()


def _at(tournament, day, hour=10):
    return dt.datetime.combine(day, dt.time(hour), tzinfo=zoneinfo.ZoneInfo(tournament.timezone))


def facet_grid_lists_every_playable_match(scorer_client, tournament, stage, match):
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


def facet_grid_rows_have_their_state_in_text(scorer_client, tournament, stage, match):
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


def facet_grid_unscored_toggle_hides_scored_rows_but_not_the_counts(
    scorer_client, tournament, stage, match
):
    scored = MatchFactory(stage=stage)
    _update(scored, status=Match.Status.COMPLETED, home_goals=2, away_goals=2)

    everything = scorer_client.get(_grid_url(tournament)).content.decode()
    counter, _ = _counter(scorer_client, tournament)
    only_counter, only = _counter(scorer_client, tournament, {"unscored": "1"})

    assert scored.code in everything and scored.code not in only
    assert match.code in only
    assert (counter["data-remaining"], counter["data-total"]) == ("1", "2")
    assert (only_counter["data-remaining"], only_counter["data-total"]) == ("1", "2")
    toggle = next(a for t, a in _Tags(only).tags if a.get("name") == "unscored")
    assert "checked" in toggle
    assert "1 of 2 left to score" in only


def facet_grid_all_scored_with_the_toggle_on_offers_show_all(scorer_client, tournament, stage):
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


def facet_grid_with_nothing_in_the_filter_says_so(scorer_client, tournament, match):
    content = scorer_client.get(_grid_url(tournament), {"league": "NOPE"}).content.decode()

    assert "No matches match these filters" in content
    assert "are scored" not in content


def facet_grid_next_match_day_looks_at_scored_matches_too(scorer_client, tournament, stage):
    later = _today(tournament) + dt.timedelta(5)
    m = MatchFactory(stage=stage, scheduled_start=_at(tournament, later))
    _update(m, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)

    content = scorer_client.get(_grid_url(tournament), {"date": _today(tournament).isoformat()})

    assert f"?date={later.isoformat()}" in content.content.decode()


def facet_grid_groups_the_matches_of_each_day_apart(scorer_client, tournament, stage):
    """A11: the same hour on two days is two groups, each naming its day and the zone."""
    tournament.timezone = "Europe/Berlin"
    tournament.save(update_fields=["timezone"])
    first, second = dt.date(2026, 11, 6), dt.date(2026, 11, 7)
    for day in (first, first, second):
        MatchFactory(stage=stage, scheduled_start=_at(tournament, day))
    MatchFactory(stage=stage, scheduled_start=None)

    def groups(**params):
        found = scorer_client.get(_grid_url(tournament), params).context["time_groups"]
        return [(group["label"], len(group["matches"])) for group in found]

    assert groups() == [
        ("Fri 6 Nov 10:00 CET", 2),
        ("Sat 7 Nov 10:00 CET", 1),
        ("Unscheduled", 1),
    ]
    assert groups(date=second.isoformat()) == [("10:00 CET", 1)]


def facet_grid_order_is_stable_across_a_save(scorer_client, tournament, stage):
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


def facet_grid_filters(scorer_client, tournament, filter_rows):
    cases = [
        ({}, ALL_ROWS),
        ({"date": "bogus"}, ALL_ROWS),
        ({"league": "IR", "date": "all"}, {"today_field", "later"}),
        ({"field": filter_rows["field"].id, "date": "all"}, {"today_field"}),
        ({"field": "abc", "date": "all"}, ALL_ROWS),
        ({"date": filter_rows["today"].isoformat()}, {"today_field", "other_league"}),
    ]
    for params, visible in cases:
        response = scorer_client.get(_grid_url(tournament), params)

        assert response.status_code == 200, params
        for name in ALL_ROWS:
            shown = filter_rows[name].code.encode() in response.content
            assert shown == (name in visible), (params, name)


def facet_date_filter_uses_tournament_timezone(scorer_client, tournament, stage):
    tournament.timezone = "Asia/Tokyo"
    # Tournament days cover the match, so no "outside the tournament dates" to-do names it.
    tournament.start_date = dt.date(2026, 4, 22)
    tournament.end_date = dt.date(2026, 4, 23)
    tournament.save(update_fields=["timezone", "start_date", "end_date"])
    # 22:00 UTC on the 22nd is 07:00 on the 23rd in Tokyo.
    match = MatchFactory(stage=stage, scheduled_start=dt.datetime(2026, 4, 22, 22, tzinfo=dt.UTC))

    local_day = scorer_client.get(_grid_url(tournament), {"date": "2026-04-23"})
    utc_day = scorer_client.get(_grid_url(tournament), {"date": "2026-04-22"})

    assert match.code.encode() in local_day.content
    assert match.code.encode() not in utc_day.content


def facet_invalid_tournament_timezone_falls_back_to_utc(scorer_client, tournament, stage):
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


def facet_json_completes_match(scorer_client, scorer, match):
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


INVALID_BODIES = [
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
]


def facet_json_invalid_input_is_422(scorer_client, match):
    for raw, field in INVALID_BODIES:
        body = {key: match.version if value is VERSION else value for key, value in raw.items()}

        response = _post(scorer_client, match, body)

        assert response.status_code == 422, raw
        payload = response.json()
        assert payload["ok"] is False and payload["reason"] == "invalid", raw
        assert field in payload["errors"], raw
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED, raw


def facet_json_malformed_body_is_422(scorer_client, match):
    response = scorer_client.post(
        _json_url(match), data="not json", content_type="application/json"
    )
    assert response.status_code == 422
    assert response.json()["reason"] == "invalid"


def facet_json_unresolved_placeholder_is_422(scorer_client, match):
    with unlogged_writes("test data: unresolved placeholder teams"):
        Match.objects.filter(pk=match.pk).update(home_team=None, away_team=None)
    response = _post(scorer_client, match, _score(match))
    assert response.status_code == 422
    assert response.json()["errors"] == {"__all__": ["match has unresolved placeholders"]}


def facet_json_single_elim_tie_is_checked_only_for_the_current_version(
    scorer_client, league, stale, status, reason
):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage)
    match = MatchFactory(stage=stage)

    score = _score(match, 2, 2)
    if stale:
        _update(match, version=match.version + 1)
    response = _post(scorer_client, match, score)

    assert response.status_code == status
    assert response.json()["reason"] == reason
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def facet_json_save_over_a_newer_one_names_who_saved_it(client_for, tournament, match):
    first, second = Client(), client_for("scorer")
    saver = make_caller("scorer", tournament)
    first.force_login(saver)
    loaded = _score(match, 3, 1)  # both people opened the grid at this version

    assert _post(first, match, loaded).status_code == 200
    response = _post(second, match, {**loaded, "home_goals": 5})

    assert response.status_code == 409
    assert response.json() == {
        "ok": False,
        "reason": "stale",
        "message": f"{match.code} was changed by {saver.get_full_name() or saver} just now. "
        "Nothing was saved.",
        "edit_url": _edit_url(match),
        "current": {
            "status": "completed",
            "home_goals": 3,
            "away_goals": 1,
            "version": loaded["version"] + 1,
        },
    }
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (3, 1)


def facet_json_non_scheduled_at_the_same_version_is_stale(scorer_client, match):
    for status in (Match.Status.CANCELLED, Match.Status.COMPLETED, Match.Status.FORFEITED):
        with unlogged_writes("test data: a match that is no longer scheduled"):
            Match.objects.filter(pk=match.pk).update(status=status, home_goals=1, away_goals=1)

        response = _post(scorer_client, match, _score(match, 5, 0))

        assert response.status_code == 409, status
        assert response.json()["reason"] == "stale", status
        match.refresh_from_db()
        assert match.home_goals == 1, status


def facet_json_propagation_failure_still_commits(scorer_client, match, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("downstream exploded")

    monkeypatch.setattr("soccer.services.match_writes.resolve_downstream_placeholders", boom)

    response = _post(scorer_client, match, _score(match, 2, 2))

    assert response.status_code == 200
    assert response.json()["propagation_failed"] is True
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def facet_json_draw_in_round_robin_reports_no_propagation_failure(scorer_client, match, caplog):
    # A 1:1 draw feeds no placeholder, so there is no winner to resolve and nothing failed.
    response = _post(scorer_client, match, _score(match, 1, 1))

    assert response.status_code == 200
    assert response.json()["propagation_failed"] is False
    assert "no winner could be determined" not in caplog.text
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def facet_draw_that_feeds_a_placeholder_still_fails_with_a_specific_reason(scorer, match, caplog):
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


def facet_json_requires_csrf(scorer, match):
    client = Client(enforce_csrf_checks=True)
    client.force_login(scorer)
    assert _post(client, match, _score(match)).status_code == 403


def facet_sequential_submits_keep_their_rows_listed(scorer_client, tournament, stage):
    matches = [MatchFactory(stage=stage) for _ in range(2)]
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


def facet_grid_steppers_are_out_of_the_tab_order(scorer_client, tournament, match):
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


def facet_grid_counter_carries_the_counts_the_js_decrements(scorer_client, tournament, stage):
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


def facet_grid_counter_reads_all_scored_with_only_placeholder_rows(
    scorer_client, tournament, match
):
    with unlogged_writes("test data: a match still waiting for its teams"):
        Match.objects.filter(pk=match.pk).update(home_team=None, away_team=None)

    counter, html = _counter(scorer_client, tournament)

    assert (counter["data-remaining"], counter["data-total"]) == ("0", "1")
    assert "ok" in counter["class"].split()
    assert "All scored" in html


def facet_grid_without_rows_has_no_counter(scorer_client, tournament):
    assert _counter(scorer_client, tournament)[0] is None


@pytest.mark.parametrize(
    "body",
    [QueryDict("confirm=points&confirm=cap"), {"confirm": ["points", "cap"]}],
    ids=["form", "json"],
)
def test_every_confirmed_warning_is_read(body):
    assert parse_confirmed(body) == ["points", "cap"]


def facet_commit_cas_takes_stage_lock(scorer, match, monkeypatch):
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


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios_part_1(request, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 1 of 3.)"""
    with facet(request, tournament) as get:  # grid_lists_every_playable_match
        facet_grid_lists_every_playable_match(
            scorer_client=get("scorer_client"),
            tournament=tournament,
            stage=get("stage"),
            match=get("match"),
        )
    with facet(request, tournament) as get:  # grid_filters
        facet_grid_filters(
            scorer_client=get("scorer_client"),
            tournament=tournament,
            filter_rows=get("filter_rows"),
        )
    with facet(request, tournament) as get:  # invalid_tournament_timezone_falls_back_to_utc
        facet_invalid_tournament_timezone_falls_back_to_utc(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # json_completes_match
        facet_json_completes_match(
            scorer_client=get("scorer_client"), scorer=get("scorer"), match=get("match")
        )
    with (
        facet(request, tournament) as get,
        patched() as p,
    ):  # json_propagation_failure_still_commits
        facet_json_propagation_failure_still_commits(
            scorer_client=get("scorer_client"), match=get("match"), monkeypatch=p.monkeypatch
        )
    with facet(
        request, tournament
    ) as get:  # json_draw_in_round_robin_reports_no_propagation_failure
        facet_json_draw_in_round_robin_reports_no_propagation_failure(
            scorer_client=get("scorer_client"), match=get("match"), caplog=get("caplog")
        )
    with facet(request, tournament) as get:  # grid_steppers_are_out_of_the_tab_order
        facet_grid_steppers_are_out_of_the_tab_order(
            scorer_client=get("scorer_client"), tournament=tournament, match=get("match")
        )
    with (
        facet(request, tournament) as get,
        patched() as p,
    ):  # commit_cas_takes_stage_lock
        facet_commit_cas_takes_stage_lock(
            scorer=get("scorer"), match=get("match"), monkeypatch=p.monkeypatch
        )


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios_part_2(request, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 2 of 3.)"""
    with facet(request, tournament) as get:  # grid_next_match_day_looks_at_scored_matches_too
        facet_grid_next_match_day_looks_at_scored_matches_too(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # grid_order_is_stable_across_a_save
        facet_grid_order_is_stable_across_a_save(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # grid_groups_the_matches_of_each_day_apart
        facet_grid_groups_the_matches_of_each_day_apart(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # date_filter_uses_tournament_timezone
        facet_date_filter_uses_tournament_timezone(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # json_unresolved_placeholder_is_422
        facet_json_unresolved_placeholder_is_422(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(request, tournament) as get:  # json_save_over_a_newer_one_names_who_saved_it
        facet_json_save_over_a_newer_one_names_who_saved_it(
            client_for=get("client_for"), tournament=tournament, match=get("match")
        )
    with facet(request, tournament) as get:  # json_requires_csrf
        facet_json_requires_csrf(scorer=get("scorer"), match=get("match"))
    with facet(request, tournament) as get:  # sequential_submits_keep_their_rows_listed
        facet_sequential_submits_keep_their_rows_listed(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # grid_counter_carries_the_counts_the_js_decrements
        facet_grid_counter_carries_the_counts_the_js_decrements(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(
        request, tournament
    ) as get:  # grid_counter_reads_all_scored_with_only_placeholder_rows
        facet_grid_counter_reads_all_scored_with_only_placeholder_rows(
            scorer_client=get("scorer_client"), tournament=tournament, match=get("match")
        )


@pytest.mark.django_db
def test_scenarios_part_3(request, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 3 of 3.)"""
    with facet(request, tournament) as get:  # grid_rows_have_their_state_in_text
        facet_grid_rows_have_their_state_in_text(
            scorer_client=get("scorer_client"),
            tournament=tournament,
            stage=get("stage"),
            match=get("match"),
        )
    with facet(
        request, tournament
    ) as get:  # grid_unscored_toggle_hides_scored_rows_but_not_the_counts
        facet_grid_unscored_toggle_hides_scored_rows_but_not_the_counts(
            scorer_client=get("scorer_client"),
            tournament=tournament,
            stage=get("stage"),
            match=get("match"),
        )
    with facet(request, tournament) as get:  # grid_all_scored_with_the_toggle_on_offers_show_all
        facet_grid_all_scored_with_the_toggle_on_offers_show_all(
            scorer_client=get("scorer_client"), tournament=tournament, stage=get("stage")
        )
    with facet(request, tournament) as get:  # grid_with_nothing_in_the_filter_says_so
        facet_grid_with_nothing_in_the_filter_says_so(
            scorer_client=get("scorer_client"), tournament=tournament, match=get("match")
        )
    with facet(request, tournament) as get:  # json_invalid_input_is_422
        facet_json_invalid_input_is_422(scorer_client=get("scorer_client"), match=get("match"))
    with facet(request, tournament) as get:  # json_malformed_body_is_422
        facet_json_malformed_body_is_422(scorer_client=get("scorer_client"), match=get("match"))
    for p0 in cases(("stale", "status", "reason"), [(False, 422, "invalid"), (True, 409, "stale")]):
        with facet(
            request, tournament
        ) as get:  # json_single_elim_tie_is_checked_only_for_the_current_version
            facet_json_single_elim_tie_is_checked_only_for_the_current_version(
                scorer_client=get("scorer_client"), league=get("league"), **p0
            )
    with facet(request, tournament) as get:  # json_non_scheduled_at_the_same_version_is_stale
        facet_json_non_scheduled_at_the_same_version_is_stale(
            scorer_client=get("scorer_client"), match=get("match")
        )
    with facet(
        request, tournament
    ) as get:  # draw_that_feeds_a_placeholder_still_fails_with_a_specific_reason
        facet_draw_that_feeds_a_placeholder_still_fails_with_a_specific_reason(
            scorer=get("scorer"), match=get("match"), caplog=get("caplog")
        )
    with facet(request, tournament) as get:  # grid_without_rows_has_no_counter
        facet_grid_without_rows_has_no_counter(
            scorer_client=get("scorer_client"), tournament=tournament
        )
