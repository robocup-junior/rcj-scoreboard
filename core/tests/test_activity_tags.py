"""Write-time tags on audit entries (#399 PR 1): ``core.activity.tags`` and its hooks."""

import json

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.activity import audit
from core.activity.audit import (
    AuditScopeError,
    audit_context,
    log_change,
    site_entries,
)
from core.activity.tags import (
    ACCESS_EVENTS,
    EVENTS,
    UPDATE,
    Tags,
    classify,
)
from core.models import RegionAdmin
from core.tests import factories
from core.tests.activity_tags_helpers import _latest, _scheduled_match
from soccer.tests import factories as soccer_factories

pytestmark = pytest.mark.django_db

CREATE, DELETE = LogEntry.Action.CREATE, LogEntry.Action.DELETE


# --- Declarations -----------------------------------------------------------------------


def test_a_declaration_without_paths_must_say_why():
    with pytest.raises(ValueError):
        Tags("setup")
    with pytest.raises(ValueError):
        Tags("setup", leagues=("league_id",), none="but why")
    with pytest.raises(ValueError):
        Tags("nonsense", none="x")


# --- Event and category rules -----------------------------------------------------------


@pytest.mark.parametrize(
    "changes,record,event",
    [
        ({"status": ["scheduled", "completed"], "home_goals": ["None", "2"]}, {}, "result_entered"),
        ({"home_goals": ["2", "3"]}, {"status": "completed"}, "result_corrected"),
        ({"status": ["completed", "forfeited"]}, {}, "forfeited"),
        ({"status": ["scheduled", "withdrawn_forfeit"]}, {}, "forfeited"),
        ({"status": ["scheduled", "cancelled"]}, {}, "cancelled"),
        ({"status": ["completed", "scheduled"]}, {}, "match_reopen"),
        ({"scheduled_start": ["None", "2026-07-01 09:00:00+00:00"]}, {}, "rescheduled"),
        ({"field": ["1", "2"]}, {"status": "scheduled"}, "rescheduled"),
        ({"home_goals": ["None", "1"]}, {"status": "scheduled"}, None),
        ({"comment": ["", "x"]}, {"status": "completed"}, None),
    ],
)
def test_match_update_events(changes, record, event):
    assert classify("soccer.Match", UPDATE, changes, record=record) == ("gameplay", event)


def test_an_explicit_event_wins_and_access_events_make_access_entries():
    assert classify("soccer.Match", UPDATE, {"status": ["completed", "scheduled"]}) == (
        "gameplay",
        "match_reopen",
    )
    assert classify("core.Tournament", UPDATE, {"is_archived": ["False", "True"]}) == (
        "access",
        "archived",
    )
    assert classify("core.Tournament", UPDATE, {"name": ["a", "b"]}) == ("setup", None)
    assert classify("soccer.Match", UPDATE, {}, event="rescheduled") == ("gameplay", "rescheduled")
    assert set(EVENTS) >= ACCESS_EVENTS


# --- What the hooks write ---------------------------------------------------------------


def test_site_entries_get_no_tags(tournament):
    RegionAdmin.objects.create(user=factories.UserFactory(), region=tournament.region)
    for entry in site_entries():
        assert not {"involves", "category", "tag_v", "source"} & set(entry.additional_data)


# --- Markers ----------------------------------------------------------------------------


def test_markers_cannot_set_derived_tags_or_name_an_unknown_source_or_event():
    match = soccer_factories.MatchFactory()
    for key in ("involves", "category", "tag_v"):
        with pytest.raises(AuditScopeError), audit_context(additional_data={key: {}}):
            pass
        with pytest.raises(AuditScopeError):
            log_change(match, action=UPDATE, changes={}, extra={key: {}})
    for marker in ({"source": "carrier_pigeon"}, {"event": "imported"}):
        with pytest.raises(ValueError), audit_context(additional_data=marker):
            pass
        with pytest.raises(ValueError):
            log_change(match, action=UPDATE, changes={}, extra=marker)
        with pytest.raises(ValueError):  # around the audit layer, too
            LogEntry.objects.create(
                content_type_id=_latest(match).content_type_id,
                object_pk=str(match.pk),
                object_repr="x",
                action=UPDATE,
                additional_data={"tournament_id": match.stage.league.tournament_id, **marker},
            )


# --- Query budget -----------------------------------------------------------------------


@pytest.fixture
def tag_queries(monkeypatch):
    """Queries run while reading ``involves`` (what tagging adds to a write), per call."""
    counts = []
    real = audit.involves_of

    def counted(obj, action):
        with CaptureQueriesContext(connection) as ctx:
            result = real(obj, action)
        counts.append(len(ctx))
        return result

    monkeypatch.setattr(audit, "involves_of", counted)
    return counts


def test_entering_a_result_adds_at_most_one_query(scorer_client, stage, tag_queries):
    match = _scheduled_match(stage)
    soccer_factories.MatchRefereeFactory(match=match)
    tag_queries.clear()
    url = reverse(
        "soccer:match_result_json",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    body = {"home_goals": 2, "away_goals": 1, "version": match.version}
    assert (
        scorer_client.post(url, json.dumps(body), content_type="application/json").status_code
        == 200
    )
    assert tag_queries and sum(tag_queries) <= 1
