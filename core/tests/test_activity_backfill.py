"""``backfill_activity_tags`` (#399 PR 2): old entries are re-tagged by the write-time rules."""

import io

import pytest
from auditlog.models import LogEntry
from django.core.management import call_command

from core.activity.audit import audit_context, log_change
from core.activity.tags import TAG_VERSION, UPDATE
from core.models import Team
from core.tests import factories
from core.tests.activity_tags_helpers import _latest, _scheduled_match
from inspection.tests import factories as isf
from soccer.models import Match
from soccer.tests import factories as soccer_factories
from tests.facets import scenario
from tests.helpers import change, post_json, url

pytestmark = pytest.mark.django_db

CREATE, DELETE = LogEntry.Action.CREATE, LogEntry.Action.DELETE

DERIVED = ("involves", "category", "event", "source", "tag_v")


def _run(*args, **kwargs) -> str:
    out = io.StringIO()
    call_command("backfill_activity_tags", *args, stdout=out, **kwargs)
    return out.getvalue()


def _tagged() -> dict:
    return {e.pk: e.additional_data for e in LogEntry.objects.filter(additional_data__tag_v__gte=1)}


def _strip(version: int | None = None) -> dict:
    """Take the tags off every tagged entry (or set an older version); return what they were."""
    before = _tagged()
    for entry in LogEntry.objects.filter(pk__in=before):
        data = {k: v for k, v in entry.additional_data.items() if k not in DERIVED}
        data.pop("context_match", None)
        if version is not None:
            data["tag_v"] = version
        LogEntry.objects.filter(pk=entry.pk).update(additional_data=data)
    return before


@pytest.fixture
def world(stage, scorer_client, scorer):
    """Entries from several models, written through their real paths."""
    tournament = stage.league.tournament
    field = factories.FieldFactory(tournament=tournament)
    field.leagues.add(stage.league)
    match = _scheduled_match(stage, field=field)
    soccer_factories.MatchRefereeFactory(match=match)
    page_url = url("soccer:match_result_json", tournament, match)
    body = {"home_goals": 2, "away_goals": 1, "version": match.version}
    response = post_json(scorer_client, page_url, body)
    assert response.status_code == 200
    isf.InspectionFactory(robot__team=match.home_team)
    return match


def facet_stripped_entries_get_the_tags_they_were_written_with(world):
    before = _strip()
    assert before and not _tagged()
    out = _run("--apply")
    after = _tagged()
    assert after == before, out
    assert "Re-tagged" in out


def facet_entries_of_an_older_tag_version_are_retagged(world):
    before = _strip(version=1)
    _run("--apply")
    assert _tagged() == before


def facet_a_dry_run_is_the_default_and_writes_nothing(world):
    _strip()
    snapshot = list(LogEntry.objects.order_by("pk").values_list("pk", "additional_data"))
    out = _run()
    assert "Would re-tag" in out and "--apply" in out
    assert list(LogEntry.objects.order_by("pk").values_list("pk", "additional_data")) == snapshot


def facet_a_second_run_changes_nothing(world):
    _strip()
    _run("--apply")
    snapshot = list(LogEntry.objects.order_by("pk").values_list("pk", "additional_data"))
    out = _run("--apply")
    assert "Re-tagged 0" in out
    assert list(LogEntry.objects.order_by("pk").values_list("pk", "additional_data")) == snapshot


def facet_batches_cover_every_entry(world):
    before = _strip()
    _run("--apply", batch=2)
    assert _tagged() == before


def facet_an_entry_for_a_deleted_match_still_names_its_teams(stage):
    match = _scheduled_match(stage)
    teams = sorted([match.home_team_id, match.away_team_id])
    pk = match.pk
    match.delete()
    before = _strip()
    out = _run("--apply")
    deleted = _latest(match, DELETE, pk=pk).additional_data
    assert deleted["involves"] == before[_latest(match, DELETE, pk=pk).pk]["involves"]
    assert deleted["involves"]["team_ids"] == teams
    assert "could not be found" not in out


def facet_a_deleted_parent_is_read_from_its_own_entries(stage):
    """A referee row whose match is gone has its ids from the match's create entry."""
    match = _scheduled_match(stage)
    assignment = soccer_factories.MatchRefereeFactory(match=match)
    teams = sorted([match.home_team_id, match.away_team_id])
    pk = assignment.pk
    stage_league = stage.league_id
    entry_pk = _latest(assignment, CREATE).pk
    _strip()
    # The match row vanishes without a cascade entry.
    type(assignment)._base_manager.filter(pk=pk)._raw_delete("default")
    Match._base_manager.filter(pk=match.pk)._raw_delete("default")
    _run("--apply")
    data = LogEntry.objects.get(pk=entry_pk).additional_data
    assert data["involves"]["team_ids"] == teams
    assert data["involves"]["league_ids"] == [stage_league]


def facet_unresolved_entries_are_reported_not_hidden(stage):
    team = factories.TeamFactory(league=stage.league)
    entry = log_change(team, action=UPDATE, changes={"name": ["a", "b"]})
    LogEntry.objects.filter(pk=entry.pk).update(
        additional_data={"tournament_id": stage.league.tournament_id}
    )
    out = _run("--apply")
    assert "core.Team" in out


def facet_site_entries_and_untagged_models_are_left_alone(tournament):
    user = factories.UserFactory()
    site = LogEntry.objects.filter(additional_data__scope="site")
    assert site.exists()
    snapshot = list(site.values_list("pk", "additional_data"))
    _run("--apply")
    assert list(site.values_list("pk", "additional_data")) == snapshot
    assert user


def facet_one_tournament_only(stage):
    other = factories.TeamFactory()
    mine = factories.TeamFactory(league=stage.league)
    _strip()
    _run("--apply", tournament=stage.league.tournament.slug)
    assert "tag_v" in _latest(mine, CREATE).additional_data
    assert "tag_v" not in _latest(other, CREATE).additional_data
    _run("--apply", tournament=str(other.league.tournament_id))
    assert "tag_v" in _latest(other, CREATE).additional_data


def facet_explicit_import_markers_survive(league):
    with audit_context(additional_data={"source": "import", "import": "teams"}):
        team = factories.TeamFactory(league=league)
    before = _strip()
    # An explicit marker is not a derived tag; put it back as it was written.
    entry = _latest(team, CREATE)
    LogEntry.objects.filter(pk=entry.pk).update(
        additional_data={**entry.additional_data, "source": "import"}
    )
    _run("--apply")
    assert _latest(team, CREATE).additional_data["source"] == "import"
    assert before


def facet_it_writes_even_for_an_archived_tournament(tournament, league):
    team = factories.TeamFactory(league=league)
    _strip()
    change(tournament, is_archived=True)
    _run("--apply")
    assert _latest(team, CREATE).additional_data["tag_v"] == TAG_VERSION
    assert Team.objects.filter(pk=team.pk).exists()


def facet_an_entry_the_backfill_cannot_tag_stops_counting_as_pending(world):
    from django.contrib.contenttypes.models import ContentType

    from core.activity.backfill import pending

    tournament_id = world.stage.league.tournament_id
    team_ct = ContentType.objects.get_for_model(Team)
    entry = LogEntry.objects.create(
        content_type=team_ct,
        object_pk="not-a-number",  # its pk cannot be read: always skipped
        object_repr="x",
        action=LogEntry.Action.UPDATE,
        changes={},
        additional_data={"tournament_id": tournament_id},
    )
    assert pending(tournament_id=tournament_id).filter(pk=entry.pk).exists()
    _run("--apply")
    assert not pending(tournament_id=tournament_id).filter(pk=entry.pk).exists()
    assert entry.__class__.objects.get(pk=entry.pk).additional_data["tag_v"] == TAG_VERSION


test_the_backfill_retags_what_the_write_path_tagged = scenario("world")


test_a_deleted_match_or_parent_is_read_from_its_own_entries = scenario(
    "stage",
    facets=[
        facet_an_entry_for_a_deleted_match_still_names_its_teams,
        facet_a_deleted_parent_is_read_from_its_own_entries,
    ],
)


# Every line it runs is covered by the other tests of the file's area.
test_the_backfill_reports_scopes_and_leaves_the_rest_alone = pytest.mark.sweep(
    scenario(
        "stage",
        "tournament",
        "league",
        facets=[
            facet_unresolved_entries_are_reported_not_hidden,
            facet_site_entries_and_untagged_models_are_left_alone,
            facet_one_tournament_only,
            facet_explicit_import_markers_survive,
            facet_it_writes_even_for_an_archived_tournament,
        ],
    )
)
