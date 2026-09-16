"""Tests for StageEntry management views (issue #14).

Covers the full CRUD surface (list / create / update / delete),
withdraw/activate status flips, bulk copy from league, unfreeze, the
freeze-gate across mutating views, the permission matrix, URL-
tampering 404s, and the auditlog deviations documented in
``docs/superpowers/specs/2026-04-19-stageentry-management-design.md``
(§6.6 bulk_create bypass; §6.7 per-row save loop for unfreeze).
"""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import StageEntry, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------


def _list_url(stage):
    return reverse(
        "tournament:entry_list",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _create_url(stage):
    return reverse(
        "tournament:entry_create",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _edit_url(entry):
    return reverse(
        "tournament:entry_edit",
        kwargs={
            "slug": entry.stage.league.tournament.slug,
            "abbrev": entry.stage.league.abbrev,
            "pk": entry.stage.pk,
            "eid": entry.pk,
        },
    )


def _delete_url(entry):
    return reverse(
        "tournament:entry_delete",
        kwargs={
            "slug": entry.stage.league.tournament.slug,
            "abbrev": entry.stage.league.abbrev,
            "pk": entry.stage.pk,
            "eid": entry.pk,
        },
    )


def _withdraw_url(entry):
    return reverse(
        "tournament:entry_withdraw",
        kwargs={
            "slug": entry.stage.league.tournament.slug,
            "abbrev": entry.stage.league.abbrev,
            "pk": entry.stage.pk,
            "eid": entry.pk,
        },
    )


def _activate_url(entry):
    return reverse(
        "tournament:entry_activate",
        kwargs={
            "slug": entry.stage.league.tournament.slug,
            "abbrev": entry.stage.league.abbrev,
            "pk": entry.stage.pk,
            "eid": entry.pk,
        },
    )


def _copy_url(stage):
    return reverse(
        "tournament:entry_copy_from_league",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _unfreeze_url(stage):
    return reverse(
        "tournament:stage_unfreeze",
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


def _entries_log_entries(entry, action=None):
    ct = ContentType.objects.get_for_model(StageEntry)
    qs = LogEntry.objects.filter(content_type=ct, object_pk=str(entry.pk))
    if action is not None:
        qs = qs.filter(action=action)
    return qs


# ---------------------------------------------------------------------------
# List view
# ---------------------------------------------------------------------------


def test_list_public_tournament_visible_to_anon(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league, name="Visible Team")
    StageEntryFactory(stage=stage, team=team)

    response = client.get(_list_url(stage))
    assert response.status_code == 200
    assert b"Visible Team" in response.content


def test_list_private_tournament_404s_for_anon(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    assert client.get(_list_url(stage)).status_code == 404


def test_list_shows_host_chrome_for_host(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    client.force_login(_make_host(t))
    response = client.get(_list_url(stage))
    assert response.status_code == 200
    assert b"Add team" in response.content
    assert b"Copy all teams" in response.content


def test_list_hides_host_chrome_for_editor(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    client.force_login(_make_editor(t))
    response = client.get(_list_url(stage))
    assert response.status_code == 200
    assert b"Add team" not in response.content
    assert b"Copy all teams" not in response.content


def test_list_404s_on_cross_league_stage_pk(client):
    t = TournamentFactory(is_public=True)
    league_a = LeagueFactory(tournament=t, abbrev="IR")
    league_b = LeagueFactory(tournament=t, abbrev="VIS")
    stage_in_b = StageFactory(league=league_b)
    # URL uses league_a's abbrev but stage_in_b's pk → 404
    url = reverse(
        "tournament:entry_list",
        kwargs={"slug": t.slug, "abbrev": league_a.abbrev, "pk": stage_in_b.pk},
    )
    assert client.get(url).status_code == 404


# ---------------------------------------------------------------------------
# Create view
# ---------------------------------------------------------------------------


def test_create_host_post_creates_entry(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    client.force_login(_make_host(t))

    response = client.post(_create_url(stage), {"team": team.pk, "group": "", "seed": ""})
    assert response.status_code == 302
    assert response.url == _list_url(stage)
    assert StageEntry.objects.filter(stage=stage, team=team).exists()


def test_create_editor_returns_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    client.force_login(_make_editor(t))

    response = client.post(_create_url(stage), {"team": team.pk})
    assert response.status_code == 403


def test_create_cross_league_team_fails(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    other_league = LeagueFactory(tournament=t, abbrev="VIS")
    stage = StageFactory(league=league)
    outside_team = TeamFactory(league=other_league)
    client.force_login(_make_host(t))

    response = client.post(_create_url(stage), {"team": outside_team.pk})
    # Team is not in the form queryset → field-level rejection, 200.
    assert response.status_code == 200
    assert not StageEntry.objects.filter(stage=stage, team=outside_team).exists()


def test_create_duplicate_team_is_rejected(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    StageEntryFactory(stage=stage, team=team)
    client.force_login(_make_host(t))

    response = client.post(_create_url(stage), {"team": team.pk})
    assert response.status_code == 200  # form re-renders
    assert StageEntry.objects.filter(stage=stage, team=team).count() == 1


# ---------------------------------------------------------------------------
# Update view
# ---------------------------------------------------------------------------


def test_update_host_edits_group_and_seed(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    entry = StageEntryFactory(stage=stage, team=team)
    client.force_login(_make_host(t))

    response = client.post(_edit_url(entry), {"group": "3", "seed": "5"})
    assert response.status_code == 302
    entry.refresh_from_db()
    assert entry.group == 3
    assert entry.seed == 5


def test_update_url_tampering_cross_stage_404(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage_a = StageFactory(league=league)
    stage_b = StageFactory(league=league)
    team = TeamFactory(league=league)
    entry_in_a = StageEntryFactory(stage=stage_a, team=team)
    # URL references stage_b.pk but entry is in stage_a → 404
    url = reverse(
        "tournament:entry_edit",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": stage_b.pk,
            "eid": entry_in_a.pk,
        },
    )
    client.force_login(_make_host(t))
    assert client.get(url).status_code == 404


def test_update_cannot_change_team(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    t1 = TeamFactory(league=league, name="Original")
    t2 = TeamFactory(league=league, name="Swapped")
    entry = StageEntryFactory(stage=stage, team=t1)
    client.force_login(_make_host(t))

    response = client.post(_edit_url(entry), {"team": t2.pk, "group": "", "seed": ""})
    # team is not a form field on update; the POST value is silently
    # ignored and the entry keeps its original team.
    assert response.status_code == 302
    entry.refresh_from_db()
    assert entry.team_id == t1.pk


# ---------------------------------------------------------------------------
# Delete view
# ---------------------------------------------------------------------------


def test_delete_host_pre_freeze_removes_entry(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage)
    client.force_login(_make_host(t))

    response = client.post(_delete_url(entry))
    assert response.status_code == 302
    assert not StageEntry.objects.filter(pk=entry.pk).exists()


def test_delete_post_on_frozen_stage_renders_error(client):
    """Pin the refusal to the exact delete-path message, not the
    generic "Withdraw" word that the delete template always carries
    in its static warning banner."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    frozen_entry = StageEntryFactory(
        stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
    )
    client.force_login(_make_host(t))

    response = client.post(_delete_url(frozen_entry))
    assert response.status_code == 200
    # Assert via the context value so the test fails loudly if the
    # tailored refusal branch is removed (the template's static
    # warning already contains "Withdraw").
    assert response.context["delete_error"] is not None
    assert "Hard delete is unavailable" in response.context["delete_error"]
    assert StageEntry.objects.filter(pk=frozen_entry.pk).exists()


def test_delete_raw_http_delete_returns_405(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage)
    client.force_login(_make_host(t))

    response = client.delete(_delete_url(entry))
    assert response.status_code == 405
    assert StageEntry.objects.filter(pk=entry.pk).exists()


def test_create_rejects_non_post_mutation_methods(client):
    """``CreateView``'s default ``ProcessFormView.put`` delegates to
    ``post`` — without ``http_method_names`` a host with a CSRF token
    could mutate via PUT and bypass the freeze-gate ``get``/``post``
    hooks entirely."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    client.force_login(_make_host(t))

    for method in ("put", "patch", "delete"):
        response = getattr(client, method)(
            _create_url(stage),
            data=f"team={team.pk}",
            content_type="application/x-www-form-urlencoded",
        )
        assert response.status_code == 405, f"{method.upper()} should be 405"
    assert not StageEntry.objects.filter(stage=stage, team=team).exists()


def test_update_rejects_non_post_mutation_methods(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    entry = StageEntryFactory(stage=stage, team=team, group=1, seed=1)
    client.force_login(_make_host(t))

    for method in ("put", "patch", "delete"):
        response = getattr(client, method)(
            _edit_url(entry),
            data="group=9&seed=9",
            content_type="application/x-www-form-urlencoded",
        )
        assert response.status_code == 405, f"{method.upper()} should be 405"
    entry.refresh_from_db()
    assert entry.group == 1
    assert entry.seed == 1


# ---------------------------------------------------------------------------
# Withdraw / Activate
# ---------------------------------------------------------------------------


def test_withdraw_flips_active_entry_to_withdrawn(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage)
    assert entry.status == StageEntry.Status.ACTIVE
    client.force_login(_make_host(t))

    response = client.post(_withdraw_url(entry))
    assert response.status_code == 302
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.WITHDRAWN


def test_activate_flips_withdrawn_entry_back_to_active(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage, status=StageEntry.Status.WITHDRAWN)
    client.force_login(_make_host(t))

    response = client.post(_activate_url(entry))
    assert response.status_code == 302
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE


def test_withdraw_refuses_advanced_entry(client):
    """Pipeline-owned statuses must not be overridable through the UI."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage, status=StageEntry.Status.ADVANCED)
    client.force_login(_make_host(t))

    response = client.post(_withdraw_url(entry))
    assert response.status_code == 302
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ADVANCED  # unchanged


def test_withdraw_works_post_freeze(client):
    """Withdraw is the designed escape hatch — must work once frozen."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(
        stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
    )
    client.force_login(_make_host(t))

    response = client.post(_withdraw_url(entry))
    assert response.status_code == 302
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.WITHDRAWN


def test_withdraw_url_tampering_cross_stage_404(client):
    """POSTing withdraw with a valid stage pk but an ``eid`` that
    belongs to a different stage must 404 and leave the outside
    entry untouched — regression guard against a future refactor
    that switches ``stage.entries.get`` for ``StageEntry.objects.get``.
    """
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage_a = StageFactory(league=league)
    stage_b = StageFactory(league=league)
    outside_entry = StageEntryFactory(stage=stage_b)
    client.force_login(_make_host(t))

    url = reverse(
        "tournament:entry_withdraw",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": stage_a.pk,  # wrong stage
            "eid": outside_entry.pk,
        },
    )
    assert client.post(url).status_code == 404
    outside_entry.refresh_from_db()
    assert outside_entry.status == StageEntry.Status.ACTIVE  # untouched


def test_activate_url_tampering_cross_stage_404(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage_a = StageFactory(league=league)
    stage_b = StageFactory(league=league)
    outside_entry = StageEntryFactory(stage=stage_b, status=StageEntry.Status.WITHDRAWN)
    client.force_login(_make_host(t))

    url = reverse(
        "tournament:entry_activate",
        kwargs={
            "slug": t.slug,
            "abbrev": league.abbrev,
            "pk": stage_a.pk,
            "eid": outside_entry.pk,
        },
    )
    assert client.post(url).status_code == 404
    outside_entry.refresh_from_db()
    assert outside_entry.status == StageEntry.Status.WITHDRAWN  # untouched


def test_status_flip_takes_the_stage_lock(client, monkeypatch):
    """The lock protocol (``Stage → StageEntry``) is the load-bearing
    correctness invariant for this module. If a future refactor
    accidentally drops ``_lock_stage_for_write`` from
    ``_flip_entry_status``, this test fails loudly — otherwise the
    behavioural tests stay green and the silent regression lands.
    """
    from core.views import stage_entry as stage_entry_views

    calls = []
    original = stage_entry_views._lock_stage_for_write

    def spy(stage):
        calls.append(stage.pk)
        return original(stage)

    monkeypatch.setattr(stage_entry_views, "_lock_stage_for_write", spy)

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage)
    client.force_login(_make_host(t))

    client.post(_withdraw_url(entry))
    assert calls == [stage.pk], "withdraw did not lock the stage row"


# ---------------------------------------------------------------------------
# Bulk copy from league
# ---------------------------------------------------------------------------


def test_bulk_copy_creates_one_entry_per_league_team(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    for i in range(4):
        TeamFactory(league=league, name=f"Team {i}")
    client.force_login(_make_host(t))

    response = client.post(_copy_url(stage))
    assert response.status_code == 302
    assert stage.entries.count() == 4


def test_bulk_copy_is_idempotent(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    for i in range(3):
        TeamFactory(league=league, name=f"Team {i}")
    client.force_login(_make_host(t))

    client.post(_copy_url(stage))
    assert stage.entries.count() == 3
    # Second call is a no-op — still 3 entries, no duplicate.
    client.post(_copy_url(stage))
    assert stage.entries.count() == 3


def test_bulk_copy_skips_already_entered_teams(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    t1 = TeamFactory(league=league)
    t2 = TeamFactory(league=league)
    StageEntryFactory(stage=stage, team=t1)  # already entered
    client.force_login(_make_host(t))

    response = client.post(_copy_url(stage))
    assert response.status_code == 302
    assert stage.entries.count() == 2
    assert stage.entries.filter(team=t2).exists()


def test_bulk_copy_blocked_on_frozen_stage(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC))
    TeamFactory(league=league)  # eligible but should not be copied
    client.force_login(_make_host(t))

    before = stage.entries.count()
    response = client.post(_copy_url(stage))
    assert response.status_code == 302
    assert stage.entries.count() == before


def test_bulk_create_ignore_conflicts_swallows_duplicate_team():
    """Direct unit test of the safety net the bulk-copy view relies on.

    Round-1 review flagged that ``bulk_copy`` previously could raise
    ``IntegrityError`` under a create-vs-bulk race. Round-1 fix added
    ``ignore_conflicts=True`` to ``bulk_create``. A view-level test
    cannot drive that race in a single-process pytest (SQLite has no
    real row lock; there is no second connection to race), so we
    exercise the safety net directly: feed ``bulk_create`` a list that
    contains a deliberate duplicate and assert it silently drops the
    conflicting row instead of raising.

    This is the assertion that would catch a regression if someone
    ever removed ``ignore_conflicts=True`` from ``StageEntryBulkCopyView``.
    """
    league = LeagueFactory()
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)

    # Pre-existing entry — the "racing manual create" in the scenario.
    StageEntryFactory(stage=stage, team=team)
    assert stage.entries.count() == 1

    # Now attempt to bulk-insert an entry for the SAME (stage, team)
    # pair. Without ``ignore_conflicts=True`` this raises IntegrityError
    # on the ``core_stageentry_stage_team_uniq`` unique constraint.
    duplicate = StageEntry(stage=stage, team=team)
    StageEntry.objects.bulk_create([duplicate], ignore_conflicts=True)

    # Silently dropped — no 500, still exactly one entry.
    assert stage.entries.count() == 1


def test_bulk_copy_view_passes_ignore_conflicts_true(client, monkeypatch):
    """The view is responsible for enabling the safety net we just
    unit-tested. A future refactor that drops ``ignore_conflicts=True``
    from ``StageEntryBulkCopyView`` would regress under a
    create-vs-bulk race — this test fails fast if that happens.
    """
    recorded = {}
    original = StageEntry.objects.bulk_create

    def spy(entries, **kwargs):
        recorded["ignore_conflicts"] = kwargs.get("ignore_conflicts")
        return original(entries, **kwargs)

    monkeypatch.setattr(StageEntry.objects, "bulk_create", spy)

    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    TeamFactory(league=league)
    client.force_login(_make_host(t))

    client.post(_copy_url(stage))
    assert recorded.get("ignore_conflicts") is True


# ---------------------------------------------------------------------------
# Freeze gate on mutating views
# ---------------------------------------------------------------------------


def test_create_get_on_frozen_stage_redirects(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC))
    client.force_login(_make_host(t))

    response = client.get(_create_url(stage))
    assert response.status_code == 302
    assert response.url == _list_url(stage)


def test_update_get_on_frozen_stage_redirects(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(
        stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
    )
    client.force_login(_make_host(t))

    response = client.get(_edit_url(entry))
    assert response.status_code == 302
    assert response.url == _list_url(stage)


# ---------------------------------------------------------------------------
# Unfreeze
# ---------------------------------------------------------------------------


def test_unfreeze_clears_frozen_at_on_all_entries(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    frozen = datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
    e1 = StageEntryFactory(stage=stage, frozen_at=frozen)
    e2 = StageEntryFactory(stage=stage, frozen_at=frozen)
    client.force_login(_make_host(t))

    response = client.post(_unfreeze_url(stage))
    assert response.status_code == 302
    e1.refresh_from_db()
    e2.refresh_from_db()
    assert e1.frozen_at is None
    assert e2.frozen_at is None


def test_unfreeze_get_renders_confirmation_and_does_not_mutate(client):
    """GET on the unfreeze URL must render the confirmation template
    and leave ``frozen_at`` untouched. This is the guardrail against
    an accidental click causing fixture regeneration."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    frozen = datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
    entry = StageEntryFactory(stage=stage, frozen_at=frozen)
    client.force_login(_make_host(t))

    response = client.get(_unfreeze_url(stage))
    assert response.status_code == 200
    assert b"destructive" in response.content
    assert b"Yes, unfreeze" in response.content
    entry.refresh_from_db()
    assert entry.frozen_at is not None  # GET is safe — no mutation


def test_unfreeze_on_unfrozen_stage_is_noop(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage)  # not frozen
    client.force_login(_make_host(t))

    response = client.post(_unfreeze_url(stage), follow=True)
    assert response.status_code == 200
    # Assert the specific banner so the "noop" behaviour is observable;
    # otherwise a test passing on 302 alone couldn't distinguish
    # "nothing to unfreeze" from the full-success branch.
    banners = [m.message for m in response.context["messages"]]
    assert any("Nothing to unfreeze" in b for b in banners), banners


def test_unfreeze_on_empty_stage_is_noop(client):
    """Edge case: direct URL post on a stage that has no entries at
    all should still be safe — no exception, no audit noise."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    client.force_login(_make_host(t))

    response = client.post(_unfreeze_url(stage), follow=True)
    assert response.status_code == 200
    banners = [m.message for m in response.context["messages"]]
    assert any("Nothing to unfreeze" in b for b in banners), banners


def test_unfreeze_editor_returns_403(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC))
    client.force_login(_make_editor(t))

    response = client.post(_unfreeze_url(stage))
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Permissions (anonymous + editor on mutating endpoints)
# ---------------------------------------------------------------------------


def test_anonymous_post_on_create_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)

    response = client.post(_create_url(stage))
    # PublicOrMemberMixin is upstream → role-guard sends anonymous to login.
    assert response.status_code in (302, 403)


def test_editor_cannot_withdraw(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage)
    client.force_login(_make_editor(t))

    assert client.post(_withdraw_url(entry)).status_code == 403
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE


def test_editor_can_view_list(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    client.force_login(_make_editor(t))
    assert client.get(_list_url(stage)).status_code == 200


# ---------------------------------------------------------------------------
# Auditlog coverage (§6.6 bulk bypass, §6.7 per-row save on unfreeze)
# ---------------------------------------------------------------------------


def test_create_view_emits_one_auditlog_create(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    client.force_login(_make_host(t))

    client.post(_create_url(stage), {"team": team.pk, "group": "", "seed": ""})
    entry = StageEntry.objects.get(stage=stage, team=team)
    assert _entries_log_entries(entry, action=LogEntry.Action.CREATE).count() == 1


def test_withdraw_emits_auditlog_update(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    entry = StageEntryFactory(stage=stage)
    client.force_login(_make_host(t))

    client.post(_withdraw_url(entry))
    updates = _entries_log_entries(entry, action=LogEntry.Action.UPDATE)
    assert updates.count() >= 1
    # The most recent update carries the status change.
    last = updates.order_by("-pk").first()
    assert "status" in last.changes


def test_bulk_copy_bypasses_auditlog(client):
    """Deliberate deviation §6.6 — ``bulk_create`` skips auditlog's
    post_save hook. Documented in the view docstring."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    for _i in range(3):
        TeamFactory(league=league)
    client.force_login(_make_host(t))

    ct = ContentType.objects.get_for_model(StageEntry)
    before = LogEntry.objects.filter(content_type=ct).count()
    client.post(_copy_url(stage))
    after = LogEntry.objects.filter(content_type=ct).count()
    # Zero StageEntry log entries added by the bulk create.
    assert after == before


def test_unfreeze_emits_one_auditlog_update_per_entry(client):
    """Assert not only the per-row count but also the shape of each
    ``LogEntry``: the acting user, and the ``frozen_at`` change
    tuple with the new value being ``None``. If auditlog registration
    ever regresses for ``StageEntry``, the count check alone could
    pass with zero-information rows; the actor+change assertions
    give the test teeth."""
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    frozen = datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
    e1 = StageEntryFactory(stage=stage, frozen_at=frozen)
    e2 = StageEntryFactory(stage=stage, frozen_at=frozen)
    host = _make_host(t)
    client.force_login(host)

    ct = ContentType.objects.get_for_model(StageEntry)
    before = LogEntry.objects.filter(content_type=ct).count()
    client.post(_unfreeze_url(stage))
    after = LogEntry.objects.filter(content_type=ct).count()
    assert after - before == 2

    for entry in (e1, e2):
        updates = _entries_log_entries(entry, action=LogEntry.Action.UPDATE)
        last = updates.order_by("-pk").first()
        assert last is not None
        # Actor must be the logged-in host — confirms the auditlog
        # middleware captured the request's user, not an anonymous
        # side-channel.
        assert last.actor == host
        # ``changes`` is stored as a JSON string or dict depending on
        # django-auditlog version; normalise.
        changes = last.changes_dict if hasattr(last, "changes_dict") else last.changes
        assert "frozen_at" in changes
        old_value, new_value = changes["frozen_at"]
        assert new_value in (None, "None")  # auditlog renders None either way
        assert old_value not in (None, "None")  # the previous frozen_at was set


# ---------------------------------------------------------------------------
# Populate from source button
# ---------------------------------------------------------------------------


def _target_with_source(*, tournament, league, source_stage, se_bracket_size=4):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league,
        order=source_stage.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source_stage)
    target.refresh_from_db()
    return target


class TestPopulateFromSourceButton:
    def test_button_visible_for_host_on_se_target_with_source(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t, abbrev="IR")
        source = StageFactory(league=league, order=1)
        target = _target_with_source(tournament=t, league=league, source_stage=source)
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" in resp.content
        assert source.name.encode() in resp.content

    def test_button_hidden_when_seed_source_missing(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content

    def test_button_hidden_when_target_is_rr(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = StageFactory(league=league, order=2)  # default RR
        SoccerStageConfigFactory(stage=target, rr_legs=1)
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content

    def test_button_hidden_when_target_has_matches(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _target_with_source(tournament=t, league=league, source_stage=source)
        MatchFactory(stage=target)
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content

    def test_button_hidden_for_non_host(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _target_with_source(tournament=t, league=league, source_stage=source)
        client.force_login(_make_editor(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content


class TestGenerateFixturesCTA:
    def test_host_sees_generate_fixtures_button_when_entries_exist(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert resp.status_code == 200
        url = reverse(
            "tournament:stage_generate_fixtures_confirm",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        assert url.encode() in resp.content
        # Copy assertion — the button label.
        assert b"Generate fixtures" in resp.content

    def test_cta_hidden_when_stage_frozen(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        # Freeze one entry to flip `is_frozen` on the list view.
        StageEntryFactory(
            stage=stage, frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)
        )
        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert b"Generate fixtures" not in resp.content

    def test_cta_hidden_for_editor(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.EDITOR,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert b"Generate fixtures" not in resp.content

    def test_cta_hidden_when_no_entries(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        # No entries.
        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        resp = client.get(_list_url(stage))
        assert b"Generate fixtures" not in resp.content


class TestUnfreezeDeletesMatches:
    def test_unfreeze_deletes_matches_and_stage_rounds(self, client):
        from django.urls import reverse

        from core.models import StageRound
        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_swiss_round
        from soccer.models import STAGE_TYPE_SWISS, Match
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_swiss_round(stage)
        assert Match.objects.filter(stage=stage).count() == 2
        assert StageRound.objects.filter(stage=stage).count() == 1

        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        url = reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        resp = client.post(url, follow=True)
        assert resp.status_code == 200
        # Matches deleted, StageRound rows deleted, frozen_at cleared.
        assert Match.objects.filter(stage=stage).count() == 0
        assert StageRound.objects.filter(stage=stage).count() == 0
        assert stage.entries.filter(frozen_at__isnull=False).count() == 0
        # Flash mentions both counts.
        msgs = [m.message for m in resp.context["messages"]]
        assert any("4" in m and "2 match" in m for m in msgs), msgs

    def test_unfreeze_with_zero_matches_still_clears_frozen_at(self, client):
        """Frozen entries + no matches (e.g. manually frozen via admin)
        still unfreeze. Preserves the existing behavior.
        """
        import datetime

        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type="round_robin")
        entry = StageEntryFactory(
            stage=stage,
            frozen_at=datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC),
        )

        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        url = reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        resp = client.post(url, follow=True)
        assert resp.status_code == 200
        entry.refresh_from_db()
        assert entry.frozen_at is None

    def test_unfreeze_confirm_page_shows_match_count(self, client):
        from django.urls import reverse

        from core.tests.factories import (
            LeagueFactory,
            StageEntryFactory,
            StageFactory,
            TournamentFactory,
        )
        from soccer.fixtures import generate_round_robin
        from soccer.models import STAGE_TYPE_ROUND_ROBIN
        from soccer.tests.factories import SoccerStageConfigFactory

        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        generate_round_robin(stage)

        user = UserFactory()
        TournamentMembershipFactory(
            user=user,
            tournament=t,
            role=TournamentMembership.Role.HOST,
        )
        client.force_login(user)
        url = reverse(
            "tournament:stage_unfreeze",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        resp = client.get(url)
        assert b"6 match" in resp.content
