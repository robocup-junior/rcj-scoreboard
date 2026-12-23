"""Match reopen service and its confirm/POST views."""

import logging

import pytest
from auditlog.models import LogEntry
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import PendingToast
from core.tests.factories import UserFactory
from soccer.models import Match
from soccer.services.match_reopen import reopen_match
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet, patched
from tests.helpers import entry_markers, make_scorer

pytestmark = pytest.mark.django_db


def _finished(stage, status=Match.Status.COMPLETED, reporter=None):
    match = MatchFactory(stage=stage)
    match.status = status
    if status == Match.Status.COMPLETED:
        match.home_goals, match.away_goals = 3, 1
        match.home_points, match.away_points = Match.auto_points_for(3, 1, stage.league.scoring())
    else:
        match.home_points, match.away_points = 0, stage.league.scoring().points_win
    match.reported_by = reporter or UserFactory()
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    return match


@pytest.fixture
def reporter(db):
    return UserFactory(email="alice@example.test")


@pytest.fixture
def match(stage, reporter):
    return _finished(stage, reporter=reporter)


@pytest.fixture
def actor(db):
    return UserFactory()


def _url(name, match):
    slug = match.stage.league.tournament.slug
    return reverse(f"soccer:{name}", kwargs={"slug": slug, "number": match.number})


# -- service -------------------------------------------------------------------


def facet_reopen_clears_result(stage, actor, status):
    match = _finished(stage, status)
    Match.objects.filter(pk=match.pk).update(home_confirmed=True, away_confirmed=True)
    match.refresh_from_db()
    pre_version = match.version

    outcome = reopen_match(match=match, actor=actor, submitted_version=pre_version)

    assert outcome.ok is True
    assert outcome.reason is None
    assert match.status == Match.Status.SCHEDULED
    for field in ("home_goals", "away_goals", "home_points", "away_points", "reported_by"):
        assert getattr(match, field) is None, field
    assert match.reported_at is None
    assert match.comment == ""
    assert (match.home_confirmed, match.away_confirmed) == (False, False)
    assert match.version == pre_version + 1


def facet_non_reopenable_status_is_terminal_mismatch(match, actor, status):
    with unlogged_writes("test data: a match in a non-reopenable status"):
        Match.objects.filter(pk=match.pk).update(status=status)
    match.refresh_from_db()
    outcome = reopen_match(match=match, actor=actor, submitted_version=match.version)
    assert (outcome.ok, outcome.reason) == (False, "terminal_mismatch")


def facet_stale_version_is_version_mismatch(match, actor):
    outcome = reopen_match(match=match, actor=actor, submitted_version=match.version + 99)
    assert (outcome.ok, outcome.reason) == (False, "version_mismatch")


def facet_nested_atomic_caller_is_refused(match, actor):
    with pytest.raises(RuntimeError), transaction.atomic():
        reopen_match(match=match, actor=actor, submitted_version=match.version)
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def facet_toast_queued_for_original_reporter(match, actor, reporter):
    outcome = reopen_match(match=match, actor=actor, submitted_version=match.version)

    assert outcome.toast_queued is True
    toast = PendingToast.objects.get(recipient=reporter)
    assert toast.level == "warning"
    assert match.code in toast.text
    assert actor.email in toast.text
    assert "re-submission" in toast.text.lower()


def facet_no_toast_when_actor_is_reporter(match, reporter):
    outcome = reopen_match(match=match, actor=reporter, submitted_version=match.version)
    assert outcome.toast_queued is False
    assert not PendingToast.objects.exists()


def facet_null_reporter_logs_and_skips_toast(match, actor, caplog):
    with unlogged_writes("test data: a result with no reporter"):
        Match.objects.filter(pk=match.pk).update(reported_by=None, reported_at=None)
    match.refresh_from_db()

    with caplog.at_level(logging.WARNING, logger="soccer.services.match_reopen"):
        outcome = reopen_match(match=match, actor=actor, submitted_version=match.version)

    assert (outcome.ok, outcome.toast_queued) == (True, False)
    assert not PendingToast.objects.exists()
    assert any("reported_by" in rec.getMessage() for rec in caplog.records)


def facet_reopen_audit_entry_is_tagged(match, actor):
    pre_version = match.version
    reopen_match(match=match, actor=actor, submitted_version=pre_version)

    entry = LogEntry.objects.get(actor=actor)
    assert entry_markers(entry) == {
        "event": "match_reopen",
        "tournament_id": match.stage.league.tournament_id,
    }
    assert "__action__" not in entry.changes_dict
    assert entry.changes_dict["status"][1] == Match.Status.SCHEDULED
    assert "version" not in entry.changes_dict  # excluded from the audit diff


def facet_stale_feeder_skips_propagation(match, actor, caplog):
    # A newer writer owns downstream state; propagating from our snapshot would undo it.
    Match.objects.filter(pk=match.pk).update(version=match.version + 2)

    with caplog.at_level(logging.INFO, logger="soccer.services.match_writes"):
        ok = resolve_downstream_placeholders_best_effort(
            match, actor=actor, expected_feeder_version=match.version + 1
        )

    assert ok is True
    assert any("skipping propagation" in rec.getMessage() for rec in caplog.records)


# -- views ---------------------------------------------------------------------


def facet_confirm_page_carries_version(host_client, match):
    response = host_client.get(_url("match_reopen_confirm", match))
    assert f'name="version" value="{match.version}"'.encode() in response.content
    assert b"Reopen match" in response.content


def facet_confirm_page_notify_line(host_client, host, stage, reporter_is_host):
    match = _finished(stage, reporter=host if reporter_is_host else UserFactory(email="bob@x.test"))
    response = host_client.get(_url("match_reopen_confirm", match))
    assert response.status_code == 200
    assert (b"will be notified" in response.content) is not reporter_is_host
    assert (b"bob@x.test" in response.content) is not reporter_is_host


def facet_scheduled_match_redirects_to_dashboard(host_client, stage, method):
    match = MatchFactory(stage=stage)
    url_name = "match_reopen_confirm" if method == "get" else "match_reopen"
    response = getattr(host_client, method)(_url(url_name, match), {"version": match.version})
    assert response.status_code == 302


def facet_bad_version_renders_409(host_client, match, data):
    if data.get("version") == "STALE":
        data = {"version": match.version + 99}
    response = host_client.post(_url("match_reopen", match), data)
    assert response.status_code == 409
    assert b"updated by someone else" in response.content
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED


def facet_propagation_failure_does_not_fail_reopen(host_client, match, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("soccer.services.match_writes.resolve_downstream_placeholders", boom)

    response = host_client.post(_url("match_reopen", match), {"version": match.version})

    assert response.status_code == 302
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert b"propagation failed" in host_client.get(response["Location"]).content.lower()


def facet_reopen_button_on_edit_page(client_for, match, role, status, visible):
    with unlogged_writes("test data: a reported match"):
        Match.objects.filter(pk=match.pk).update(status=status)
    response = client_for(role).get(_url("match_edit", match))
    assert response.status_code == 200
    assert (b"Reopen match" in response.content) is visible
    assert (_url("match_reopen_confirm", match).encode() in response.content) is visible


def facet_reporter_sees_toast_once_and_row_is_back(client, host, tournament, match, reporter):
    make_scorer(tournament, reporter)
    client.force_login(host)
    client.post(_url("match_reopen", match), {"version": match.version})
    client.force_login(reporter)
    grid = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})

    first = client.get(grid, {"date": "all"})
    second = client.get(grid, {"date": "all"})

    assert b"was reopened by" in first.content
    assert b"was reopened by" not in second.content
    assert f'data-submit-url="{_url("match_result_json", match)}"'.encode() in first.content


def facet_reopen_refused_when_the_field_no_longer_serves_the_league(
    host_client, match, actor, tournament
):
    from core.models import Field
    from core.tests.factories import FieldFactory, LeagueFactory

    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    field = FieldFactory(tournament=tournament, name="Table 1")
    field.leagues.set([match.stage.league, other])
    with unlogged_writes("test data: the match was played on the shared field"):
        Match.objects.filter(pk=match.pk).update(field=field)
    field.leagues.set([other])  # the league was removed from the field afterwards
    assert not Field.usable_by(match.stage.league).filter(pk=field.pk).exists()
    match.refresh_from_db()

    outcome = reopen_match(match=match, actor=actor, submitted_version=match.version)
    assert outcome.reason == "field_not_shared"
    assert outcome.message == (
        f"Field Table 1 no longer serves league {match.stage.league.abbrev}: share the field "
        f"with {match.stage.league.abbrev} again or move the match first."
    )
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED

    response = host_client.post(
        _url("match_reopen", match), {"version": match.version}, follow=True
    )
    assert "no longer serves league" in response.content.decode()
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED

    field.leagues.set([match.stage.league])  # shared again: reopen works
    assert reopen_match(match=match, actor=actor, submitted_version=match.version).ok


@pytest.mark.django_db
def test_scenarios_part_1(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 1 of 2.)"""
    with facet(request) as get:  # stale_version_is_version_mismatch
        facet_stale_version_is_version_mismatch(match=get("match"), actor=get("actor"))
    with facet(request) as get:  # nested_atomic_caller_is_refused
        facet_nested_atomic_caller_is_refused(match=get("match"), actor=get("actor"))
    with facet(request) as get:  # stale_feeder_skips_propagation
        facet_stale_feeder_skips_propagation(
            match=get("match"), actor=get("actor"), caplog=get("caplog")
        )
    with facet(request) as get:  # confirm_page_carries_version
        facet_confirm_page_carries_version(host_client=get("host_client"), match=get("match"))
    for p0 in cases("method", ["get", "post"]):
        with facet(request) as get:  # scheduled_match_redirects_to_dashboard
            facet_scheduled_match_redirects_to_dashboard(
                host_client=get("host_client"), stage=get("stage"), **p0
            )
    for p0 in cases("data", [{"version": "STALE"}, {}, {"version": 10**20}]):
        with facet(request) as get:  # bad_version_renders_409
            facet_bad_version_renders_409(host_client=get("host_client"), match=get("match"), **p0)
    with (
        facet(request) as get,
        patched() as p,
    ):  # propagation_failure_does_not_fail_reopen
        facet_propagation_failure_does_not_fail_reopen(
            host_client=get("host_client"), match=get("match"), monkeypatch=p.monkeypatch
        )
    with facet(request) as get:  # reporter_sees_toast_once_and_row_is_back
        facet_reporter_sees_toast_once_and_row_is_back(
            client=get("client"),
            host=get("host"),
            tournament=get("tournament"),
            match=get("match"),
            reporter=get("reporter"),
        )


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios_part_2(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 2 of 2.)"""
    for p0 in cases("status", [Match.Status.COMPLETED, Match.Status.FORFEITED]):
        with facet(request) as get:  # reopen_clears_result
            facet_reopen_clears_result(stage=get("stage"), actor=get("actor"), **p0)
    for p0 in cases("status", [Match.Status.SCHEDULED, Match.Status.WITHDRAWN_FORFEIT]):
        with facet(request) as get:  # non_reopenable_status_is_terminal_mismatch
            facet_non_reopenable_status_is_terminal_mismatch(
                match=get("match"), actor=get("actor"), **p0
            )
    with facet(request) as get:  # toast_queued_for_original_reporter
        facet_toast_queued_for_original_reporter(
            match=get("match"), actor=get("actor"), reporter=get("reporter")
        )
    with facet(request) as get:  # no_toast_when_actor_is_reporter
        facet_no_toast_when_actor_is_reporter(match=get("match"), reporter=get("reporter"))
    with facet(request) as get:  # null_reporter_logs_and_skips_toast
        facet_null_reporter_logs_and_skips_toast(
            match=get("match"), actor=get("actor"), caplog=get("caplog")
        )
    with facet(request) as get:  # reopen_audit_entry_is_tagged
        facet_reopen_audit_entry_is_tagged(match=get("match"), actor=get("actor"))
    for p0 in cases("reporter_is_host", [False, True]):
        with facet(request) as get:  # confirm_page_notify_line
            facet_confirm_page_notify_line(
                host_client=get("host_client"), host=get("host"), stage=get("stage"), **p0
            )
    for p0 in cases(
        "role,status,visible",
        [
            ("host", Match.Status.COMPLETED, True),
            ("scorer", Match.Status.COMPLETED, True),
            ("host", Match.Status.CANCELLED, False),
        ],
    ):
        with facet(request) as get:  # reopen_button_on_edit_page
            facet_reopen_button_on_edit_page(client_for=get("client_for"), match=get("match"), **p0)
    with facet(request) as get:  # reopen_refused_when_the_field_no_longer_serves_the_league
        facet_reopen_refused_when_the_field_no_longer_serves_the_league(
            host_client=get("host_client"),
            match=get("match"),
            actor=get("actor"),
            tournament=get("tournament"),
        )
