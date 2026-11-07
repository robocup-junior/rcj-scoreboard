"""rescue 0004-0006: a config per (league, material kind), backfilled from the old OneToOnes."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("rescue", "0003_rescueround_slot_minutes")]
AFTER = [("rescue", "0006_document_config_required")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    # Keep core (and soccer) at their latest schema: only rescue (and documents, which
    # depends on it) moves.
    leaves = [n for n in executor.loader.graph.leaf_nodes() if n[0] not in ("rescue", "documents")]
    targets = [*targets, *leaves]
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _rescue_leaf():
    """The latest rescue and documents migrations, computed so the teardown never goes stale."""
    executor = MigrationExecutor(connection)
    return [n for n in executor.loader.graph.leaf_nodes() if n[0] in ("rescue", "documents")]


@pytest.fixture
def at_before():
    apps = _migrate(BEFORE)
    yield apps
    _migrate(_rescue_leaf())


@pytest.mark.django_db(transaction=True)
def test_forward_backfills_documents_and_blocks_and_reverse_restores(at_before):
    apps = at_before
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Team = apps.get_model("core", "Team")
    Profile = apps.get_model("rescue", "RescueTeamProfile")
    Document = apps.get_model("rescue", "RescueTeamDocument")
    Config = apps.get_model("rescue", "RescueDocumentConfig")
    Block = apps.get_model("rescue", "RescueReviewBlock")

    tournament = Tournament.objects.create(
        name="T", slug="t-mig", start_date="2026-01-01", end_date="2026-01-02"
    )
    with_config = League.objects.create(
        tournament=tournament, name="Line", abbrev="LN", league_type="rescue", order=0
    )
    without_config = League.objects.create(
        tournament=tournament, name="Maze", abbrev="MZ", league_type="rescue", order=1
    )
    Config.objects.create(tournament=tournament, league=with_config, enabled=True)
    team_a = Team.objects.create(league=with_config, name="A")
    team_b = Team.objects.create(league=without_config, name="B")
    doc_a = Document.objects.create(profile=Profile.objects.create(team=team_a), answers={"q": 1})
    doc_b = Document.objects.create(profile=Profile.objects.create(team=team_b))
    block = Block.objects.create(league=without_config, client_key="k", title="Rubric")

    apps = _migrate(AFTER)
    Config = apps.get_model("rescue", "RescueDocumentConfig")
    Document = apps.get_model("rescue", "RescueTeamDocument")
    Block = apps.get_model("rescue", "RescueReviewBlock")

    existing = Config.objects.get(league_id=with_config.pk)
    assert existing.kind == "document" and existing.enabled
    # Rescue behaviour is unchanged by the new columns.
    assert existing.late_policy == "closed" and existing.score_mode == "normalized"
    assert not existing.counts_toward_ranking
    created = Config.objects.get(league_id=without_config.pk)
    assert created.kind == "document" and not created.enabled
    assert Document.objects.get(pk=doc_a.pk).config_id == existing.pk
    assert Document.objects.get(pk=doc_a.pk).answers == {"q": 1}
    assert Document.objects.get(pk=doc_b.pk).config_id == created.pk
    assert Block.objects.get(pk=block.pk).config_id == created.pk
    assert Config.objects.count() == 2

    # Reverse is possible while only ``document`` configs exist.
    _migrate(BEFORE)
    apps = _migrate(AFTER)


@pytest.mark.django_db(transaction=True)
def test_reverse_refuses_when_another_material_kind_exists(at_before):
    apps = _migrate(AFTER)
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Config = apps.get_model("rescue", "RescueDocumentConfig")
    tournament = Tournament.objects.create(
        name="T2", slug="t-mig2", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = League.objects.create(tournament=tournament, name="Open", abbrev="OP", order=0)
    Config.objects.create(tournament=tournament, league=league, kind="tdp")
    with pytest.raises(RuntimeError, match="another material kind"):
        _migrate(BEFORE)
    Config.objects.filter(kind="tdp").delete()
