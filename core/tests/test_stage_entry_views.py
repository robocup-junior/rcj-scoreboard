"""StageEntry list / CRUD / withdraw / reset to source / unfreeze views."""

import datetime
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import League, StageEntry, StageRound
from core.tests.facet_runner import rolled_back, run_facets
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from core.views import stage_entry as stage_entry_views
from soccer.fixtures import generate_round_robin, generate_swiss_round
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, SoccerStageConfig
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission, stage_entry_tokens

pytestmark = pytest.mark.django_db

FROZEN = datetime.datetime(2099, 4, 19, tzinfo=datetime.UTC)


def _url(name, stage, entry=None):
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    if entry is not None:
        kwargs["eid"] = entry.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _messages(response):
    return [m.message for m in response.context["messages"]]


def _entry_log(entry, action):
    ct = ContentType.objects.get_for_model(StageEntry)
    return LogEntry.objects.filter(content_type=ct, object_pk=str(entry.pk), action=action)


def _burn_entry_id(league):
    """With entry.pk == stage.pk a view reading the wrong URL kwarg still passes."""
    burnt = StageEntryFactory(stage=StageFactory(league=league))
    burnt.delete()
    burnt.team.delete()
    burnt.stage.delete()


@pytest.fixture
def entry(stage):
    _burn_entry_id(stage.league)
    return StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league, name="Entered"))


@pytest.fixture
def frozen_entry(stage):
    _burn_entry_id(stage.league)
    return StageEntryFactory(stage=stage, frozen_at=FROZEN)


# --- permissions / scoping --------------------------------------------------


# Not a public page (core.mixins.PUBLIC_PAGES): a linked referee is the low role.
def facet_list_shows_entries_and_host_chrome(client_for, public_tournament, entry):
    for role, chrome in (("referee", False), ("host", True)):
        body = client_for(role).get(_url("entry_list", entry.stage)).content
        assert b"Entered" in body, role
        assert (b"Add team" in body) is chrome, role
        assert (b"Add missing teams from" in body) is chrome, role


def facet_stage_actions_are_offered_only_on_soccer_stages(client, tournament):
    # StageActionView is soccer-only: on a rescue stage both buttons would lead to a 404.
    committee = UserFactory()
    give_permission(committee, tournament, "soccer.committee")
    give_permission(committee, tournament, "rescue.committee")
    client.force_login(committee)
    for app in ("soccer", "rescue"):
        with rolled_back(app):
            league_type = League.Type.SOCCER if app == "soccer" else League.Type.RESCUE
            league = LeagueFactory(
                tournament=tournament, abbrev=app[:2].upper(), league_type=league_type
            )
            stage = StageFactory(league=league, league_app=app)
            StageEntryFactory(stage=stage, team=TeamFactory(league=league), frozen_at=FROZEN)
            # bulk_create skips Match.save(), which needs soccer scoring and fails in a rescue league.
            with unlogged_writes("test data: a match in a non-soccer league"):
                Match.objects.bulk_create(
                    [
                        Match(
                            stage=stage,
                            tournament=tournament,
                            sequence=1,
                            status=Match.Status.SCHEDULED,
                        )
                    ]
                )

            body = client.get(_url("entry_list", stage)).content.decode()

            assert (_url("stage_autoplace_confirm", stage) in body) is (app == "soccer"), app
            assert _url("stage_generate_fixtures_confirm", stage) not in body, app


def facet_stage_of_another_league_404s(client_for, public_tournament, league):
    foreign = StageFactory(league=LeagueFactory(tournament=public_tournament, abbrev="VIS"))
    url = reverse(
        "tournament:entry_list",
        kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev, "pk": foreign.pk},
    )
    assert client_for("referee").get(url).status_code == 404


def facet_entry_of_another_stage_404s(host_client, league, entry):
    other_stage = StageFactory(league=league)
    for name in ("entry_delete", "entry_withdraw", "entry_activate"):
        assert host_client.post(_url(name, other_stage, entry)).status_code == 404, name
        entry.refresh_from_db()
        assert entry.status == StageEntry.Status.ACTIVE, name


def facet_form_views_reject_non_post_mutations(host_client, entry):
    # Only POST writes; ProcessFormView.put would delegate to post.
    team = TeamFactory(league=entry.stage.league)
    for name in ("entry_create", "entry_bulk_update"):
        for method in ("put", "delete"):
            response = getattr(host_client, method)(
                _url(name, entry.stage),
                data=f"team={team.pk}&group=9&seed=9",
                content_type="application/x-www-form-urlencoded",
            )
            assert response.status_code == 405, (name, method)
            entry.refresh_from_db()
            assert entry.group != 9
            assert StageEntry.objects.count() == 1


# --- create / edit / delete ------------------------------------------------


def facet_create_adds_entry_and_is_audited(host_client, stage):
    team = TeamFactory(league=stage.league)
    response = host_client.post(_url("entry_create", stage), {"team": team.pk})
    assert response.url == _url("entry_list", stage)
    created = StageEntry.objects.get(stage=stage, team=team)
    assert _entry_log(created, LogEntry.Action.CREATE).count() == 1


def facet_create_rejects_ineligible_team(host_client, entry):
    stage = entry.stage
    other_league = TeamFactory(league=LeagueFactory(tournament=stage.league.tournament))
    for team in (entry.team, other_league):  # already entered, then of another league
        response = host_client.post(_url("entry_create", stage), {"team": team.pk})
        assert response.status_code == 400, team
        assert StageEntry.objects.count() == 1


def _bulk_body(entries, edits=None, opened=None):
    """POST body of the inline form for ``entries``; ``edits`` maps entry -> (group, seed),
    ``opened`` entry -> the token of the page (default: a page opened now)."""
    edits = edits or {}
    opened = opened or stage_entry_tokens(entries)
    body = {
        "form-TOTAL_FORMS": str(len(entries)),
        "form-INITIAL_FORMS": str(len(entries)),
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
    }
    for i, entry in enumerate(entries):
        group, seed = edits.get(entry, (entry.group, entry.seed))
        body.update(
            {
                f"form-{i}-id": str(entry.pk),
                f"form-{i}-group": "" if group is None else str(group),
                f"form-{i}-seed": "" if seed is None else str(seed),
                f"form-{i}-token": opened.get(entry, ""),
            }
        )
    return body


def facet_list_shows_inline_group_and_seed_inputs_to_hosts_only(client_for, entry):
    host_body = client_for("host").get(_url("entry_list", entry.stage)).content.decode()
    assert 'form="bulk-form" class="btn">Save<' in host_body
    assert 'name="form-0-group"' in host_body
    assert _url("entry_bulk_update", entry.stage) in host_body
    scorer_body = client_for("referee").get(_url("entry_list", entry.stage)).content.decode()
    assert 'form="bulk-form" class="btn">Save<' not in scorer_body
    assert 'name="form-0-group"' not in scorer_body


def facet_list_has_no_inline_inputs_once_frozen(host_client, frozen_entry):
    body = host_client.get(_url("entry_list", frozen_entry.stage)).content.decode()
    assert 'form="bulk-form" class="btn">Save<' not in body
    assert 'name="form-0-group"' not in body


def facet_bulk_update_writes_only_changed_rows_and_logs_them(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    c = StageEntryFactory(stage=stage)
    body = _bulk_body([a, b, c], {b: (2, 7)})
    response = host_client.post(_url("entry_bulk_update", stage), body)
    assert response.status_code == 302
    assert response.url == _url("entry_list", stage)
    for e in (a, b, c):
        e.refresh_from_db()
    assert (a.group, a.seed) == (1, 1)
    assert (b.group, b.seed) == (2, 7)
    assert (c.group, c.seed) == (None, None)
    assert _entry_log(b, LogEntry.Action.UPDATE).count() == 1
    assert _entry_log(a, LogEntry.Action.UPDATE).count() == 0
    assert _entry_log(c, LogEntry.Action.UPDATE).count() == 0
    changes = _entry_log(b, LogEntry.Action.UPDATE).get().changes
    assert changes["seed"] == ["2", "7"]


def facet_bulk_update_can_clear_a_value(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    host_client.post(_url("entry_bulk_update", stage), _bulk_body([a], {a: (None, 1)}))
    a.refresh_from_db()
    assert (a.group, a.seed) == (None, 1)


def facet_bulk_update_without_changes_says_so(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    response = host_client.post(_url("entry_bulk_update", stage), _bulk_body([a]), follow=True)
    assert "No changes to save." in _messages(response)
    assert not _entry_log(a, LogEntry.Action.UPDATE).exists()


def facet_bulk_update_reports_a_concurrent_edit_and_writes_nothing(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    opened = stage_entry_tokens([a, b])
    StageEntry.objects.filter(pk=b.pk).update(seed=9)  # someone else saved meanwhile
    body = _bulk_body([a, b], {a: (1, 5), b: (1, 3)}, opened)
    response = host_client.post(_url("entry_bulk_update", stage), body)
    assert response.status_code == 409
    body = response.content.decode()
    assert "changed meanwhile" in body
    a.refresh_from_db()
    b.refresh_from_db()
    assert a.seed == 1  # nothing saved, even the row that did not conflict
    assert b.seed == 9
    # The host's submitted values are kept, and only the conflicting row is highlighted.
    formset = response.context["bulk_formset"]
    forms = {f.instance.pk: f for f in formset}
    assert forms[a.pk]["seed"].value() == "5"
    assert forms[b.pk]["seed"].value() == "3"
    assert not forms[a.pk].conflict
    assert forms[b.pk].conflict
    assert body.count("table-warning") == 1
    assert 'aria-describedby="id_form-1-seed_errors"' in body
    [link] = re.findall(r'href="([^"]+)" target="_blank" rel="noopener" data-stale-reload', body)
    assert link == _url("entry_list", stage)
    assert re.search(r'<details class="panel teams-collapsed" id="fx-groups"[^>]* open>', body)
    # Its token is now the stored row's, so saving again is an explicit overwrite.
    assert forms[b.pk]["token"].value() == stage_entry_tokens([b])[b]
    assert forms[a.pk]["token"].value() == opened[a]
    again = {a: opened[a], b: forms[b.pk]["token"].value()}
    body2 = _bulk_body([a, b], {a: (1, 5), b: (1, 3)}, again)
    assert host_client.post(_url("entry_bulk_update", stage), body2).status_code == 302
    b.refresh_from_db()
    assert b.seed == 3


def facet_bulk_update_does_not_conflict_on_an_untouched_row_edited_meanwhile(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    opened = stage_entry_tokens([a, b])
    with unlogged_writes("test data: a concurrent edit of one row"):
        StageEntry.objects.filter(pk=b.pk).update(seed=9)
    body = _bulk_body([a, b], {a: (1, 5)}, opened)
    # b is submitted with its old values: not a host edit, so it is left alone.
    response = host_client.post(_url("entry_bulk_update", stage), body)
    assert response.status_code == 302
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.seed, b.seed) == (5, 9)


def facet_bulk_update_warns_about_duplicate_seeds_but_saves(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    response = host_client.post(
        _url("entry_bulk_update", stage), _bulk_body([a, b], {b: (1, 1)}), follow=True
    )
    assert any("share a seed" in m for m in _messages(response))
    b.refresh_from_db()
    assert b.seed == 1


def facet_bulk_update_refuses_a_frozen_stage(host_client, frozen_entry):
    entry = frozen_entry
    body = _bulk_body([entry], {entry: (4, 4)})
    response = host_client.post(_url("entry_bulk_update", entry.stage), body, follow=True)
    assert any("locked" in m for m in _messages(response))
    entry.refresh_from_db()
    assert (entry.group, entry.seed) == (None, None)


def facet_bulk_update_rejects_bad_numbers_and_foreign_ids(host_client, stage, league):
    a = StageEntryFactory(stage=stage)
    foreign = StageEntryFactory(stage=StageFactory(league=league))
    bad = _bulk_body([a], {a: (-1, 1)})
    response = host_client.post(_url("entry_bulk_update", stage), bad)
    assert response.status_code == 200
    body = response.content.decode()
    assert "Not saved" in body
    # The invalid input itself is flagged and points at a message, not only the summary.
    assert 'aria-invalid="true"' in body
    assert 'aria-describedby="id_form-0-group_errors"' in body
    assert 'id="id_form-0-group_errors"' in body
    assert "is-invalid" in body
    tampered = _bulk_body([foreign], {foreign: (3, 3)})
    response = host_client.post(_url("entry_bulk_update", stage), tampered)
    assert response.status_code == 409
    assert [f.instance.pk for f in response.context["bulk_formset"]] == [a.pk]
    a.refresh_from_db()
    foreign.refresh_from_db()
    assert (a.group, foreign.group) == (None, None)


def facet_delete_removes_entry(host_client, entry):
    assert host_client.post(_url("entry_delete", entry.stage, entry)).status_code == 302
    assert not StageEntry.objects.filter(pk=entry.pk).exists()


def facet_delete_refused_on_a_frozen_stage(host_client, frozen_entry):
    response = host_client.post(_url("entry_delete", frozen_entry.stage, frozen_entry))
    assert response.status_code == 200
    # The static warning always says "Withdraw"; pin the tailored refusal instead.
    assert "Remove is unavailable" in response.context["delete_error"]
    assert StageEntry.objects.filter(pk=frozen_entry.pk).exists()
    # A direct GET shows the refusal, not the confirm box and its button.
    page = host_client.get(_url("entry_delete", frozen_entry.stage, frozen_entry))
    assert "Remove is unavailable" in page.content.decode()
    assert "btn-danger" not in page.content.decode()


def facet_delete_confirm_says_what_goes(host_client, stage):
    entry = StageEntryFactory(stage=stage, group=2, seed=3)
    body = host_client.get(_url("entry_delete", stage, entry)).content.decode()
    assert "Nothing else is deleted" in body
    assert "group 2 and seed 3" in body


def facet_delete_refused_when_the_team_has_a_reported_match(host_client, stage):
    entry = StageEntryFactory(stage=stage)
    other = StageEntryFactory(stage=stage)
    MatchFactory(
        stage=stage,
        home_team=entry.team,
        away_team=other.team,
    )
    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(stage=stage).update(status=Match.Status.COMPLETED)
    response = host_client.post(_url("entry_delete", stage, entry))
    assert response.status_code == 200
    assert "reported match" in response.context["delete_error"]
    assert StageEntry.objects.filter(pk=entry.pk).exists()


def facet_remove_button_is_offered_only_before_the_stage_is_frozen(host_client, entry, swiss_stage):
    remove = _url("entry_delete", entry.stage, entry)
    assert remove in host_client.get(_url("entry_list", entry.stage)).content.decode()
    body = host_client.get(_url("entry_list", swiss_stage)).content.decode()
    assert ">Remove</a>" not in body
    assert "Withdraw" in body


# --- withdraw / activate ----------------------------------------------------


def facet_status_flip(host_client, stage):
    for name, start, end in (
        ("entry_withdraw", StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN),
        ("entry_activate", StageEntry.Status.WITHDRAWN, StageEntry.Status.ACTIVE),
        # Pipeline-owned statuses are never overwritten from the UI.
        ("entry_withdraw", StageEntry.Status.ADVANCED, StageEntry.Status.ADVANCED),
    ):
        entry = StageEntryFactory(stage=stage, status=start)
        assert host_client.post(_url(name, stage, entry)).status_code == 302, (name, start)
        entry.refresh_from_db()
        assert entry.status == end, (name, start)


def facet_withdraw_page_lists_open_matches_and_changes_nothing(host_client, stage):
    home = StageEntryFactory(stage=stage)
    away = StageEntryFactory(stage=stage)
    open_match = MatchFactory(stage=stage, home_team=home.team, away_team=away.team)
    done = MatchFactory(stage=stage, home_team=home.team, away_team=away.team)
    done.status = Match.Status.CANCELLED
    done.save()
    response = host_client.get(_url("entry_withdraw", stage, home))
    assert response.status_code == 200
    page = response.content.decode()
    assert "has 1 open match:" in page
    assert f"#{open_match.number}" in page and f"#{done.number}" not in page
    assert "Forfeit each match" in page and "Reschedule the rounds" in page
    home.refresh_from_db()
    open_match.refresh_from_db()
    assert home.status == StageEntry.Status.ACTIVE
    assert open_match.status == Match.Status.SCHEDULED


def facet_withdraw_question_for_the_pop_up_is_the_pages_question(host_client, stage):
    home = StageEntryFactory(stage=stage)
    away = StageEntryFactory(stage=stage)
    match = MatchFactory(
        stage=stage, home_team=home.team, away_team=away.team, scheduled_start=None
    )
    response = host_client.get(
        _url("entry_withdraw", stage, home), headers={"X-Requested-With": "fetch"}
    )
    assert response.status_code == 200
    assert response.json() == {
        "title": f"Withdraw {home.team.name} from {stage.name}?",
        "body": [
            f"Withdraw takes {home.team.name} out of {stage.name}; Re-activate on the team "
            "list undoes it. A withdrawn team gets no new fixtures in this stage, and its "
            "results so far stay in the standings. Nothing else changes: no match is "
            "forfeited, moved or cancelled for you.",
            "After withdrawing, forfeit each open match if the team might come back, or "
            "reschedule the rounds if it will not. A to-do stays on the dashboard until none "
            "of these matches is open.",
            f"{home.team.name} has 1 open match:",
        ],
        "lines": [f"#{match.number} not scheduled: {home.team.name} vs {away.team.name}"],
        "action": f"Yes, withdraw {home.team.name}",
    }
    home.refresh_from_db()
    assert home.status == StageEntry.Status.ACTIVE


def facet_withdraw_question_for_a_team_no_longer_active_sends_the_pop_up_to_the_page(
    host_client, stage
):
    entry = StageEntryFactory(stage=stage, status=StageEntry.Status.WITHDRAWN)
    url = _url("entry_withdraw", stage, entry)
    response = host_client.get(url, headers={"X-Requested-With": "fetch"})
    assert response.status_code == 409 and response.json()["ok"] is False
    # The page the pop-up then opens says so once (the question queued no message).
    page = host_client.get(url, follow=True).content.decode()
    assert page.count(f"{entry.team.name} is already withdrawn.") == 1


def facet_withdraw_works_after_freeze_and_is_audited(host_client, frozen_entry):
    host_client.post(_url("entry_withdraw", frozen_entry.stage, frozen_entry))
    frozen_entry.refresh_from_db()
    assert frozen_entry.status == StageEntry.Status.WITHDRAWN
    last_update = _entry_log(frozen_entry, LogEntry.Action.UPDATE).order_by("-pk").first()
    assert "status" in last_update.changes


def facet_status_flip_takes_the_stage_lock(host_client, entry, monkeypatch):
    calls = []
    original = stage_entry_views._lock_stage_for_write

    def spy(stage):
        calls.append(stage.pk)
        return original(stage)

    with monkeypatch.context() as patch:
        patch.setattr(stage_entry_views, "_lock_stage_for_write", spy)
        host_client.post(_url("entry_withdraw", entry.stage, entry))
    assert calls == [entry.stage.pk]


# --- reset to source (first stage) -------------------------------------------------------------


def facet_reset_enters_missing_teams_idempotently(host_client, entry):
    stage = entry.stage
    for _ in range(3):
        TeamFactory(league=stage.league)
    assert host_client.post(_url("entry_populate_from_source", stage)).status_code == 302
    assert stage.entries.count() == 4
    host_client.post(_url("entry_populate_from_source", stage))
    assert stage.entries.count() == 4


def facet_reset_blocked_on_a_frozen_stage(host_client, frozen_entry):
    TeamFactory(league=frozen_entry.stage.league)
    host_client.post(_url("entry_populate_from_source", frozen_entry.stage))
    assert frozen_entry.stage.entries.count() == 1


# --- unfreeze --------------------------------------------------------------


def facet_unfreeze_get_confirms_without_mutating(host_client, stage):
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_round_robin(stage)
    team_list = host_client.get(_url("entry_list", stage)).content.decode()
    assert f'href="{_url("stage_unfreeze", stage)}">Delete all matches of this stage…' in team_list
    page = host_client.get(_url("stage_unfreeze", stage)).content.decode()
    # Red, says it is every round, and counts what goes (PA-01).
    assert "alert-danger" in page and "every match in every round" in page
    assert f"Delete all 6 matches of {stage.name}</button>" in page
    assert stage.entries.filter(frozen_at__isnull=False).count() == 4


def facet_unfreeze_clears_frozen_at_with_one_audit_row_per_entry(host_client, host, stage):
    entries = [StageEntryFactory(stage=stage, frozen_at=FROZEN) for _ in range(2)]
    response = host_client.post(_url("stage_unfreeze", stage), follow=True)
    assert any("Its team list is unlocked" in m for m in _messages(response))
    for entry in entries:
        entry.refresh_from_db()
        assert entry.frozen_at is None
        (log,) = _entry_log(entry, LogEntry.Action.UPDATE)
        assert log.actor == host
        old_value, new_value = log.changes_dict["frozen_at"]
        assert new_value in (None, "None")
        assert old_value not in (None, "None")


def facet_unfreeze_deletes_matches_and_rounds(host_client, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=1)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    response = host_client.post(_url("stage_unfreeze", stage), follow=True)
    assert not Match.objects.filter(stage=stage).exists()
    assert not StageRound.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()
    assert any(f"Deleted all 2 matches of {stage.name}." in m for m in _messages(response))


def facet_unfreeze_with_nothing_frozen_is_a_noop(host_client, stage):
    for with_entry in (False, True):
        if with_entry:
            StageEntryFactory(stage=stage)
        response = host_client.post(_url("stage_unfreeze", stage), follow=True)
        assert any(f"{stage.name} has no matches to delete." in m for m in _messages(response))


# --- list buttons ----------------------------------------------------------


@pytest.fixture
def se_target(public_tournament, league):
    """A single-elim stage seeded from an earlier stage, with no matches yet."""
    source = StageFactory(league=league, name="Source Groups", order=1)
    target = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=2)
    SoccerStageConfigFactory(stage=target, se_bracket_size=4)
    with unlogged_writes("test data: seed from the earlier stage"):
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)
    return target


def facet_reset_button_and_source_notice_shown_to_host_for_a_seeded_stage(client_for, se_target):
    body = client_for("host").get(_url("entry_list", se_target)).content.decode()
    # The source has no results yet: the button is there but disabled, and the notice says why.
    assert "Add teams from Source Groups" in body
    assert _url("entry_populate_from_source", se_target) not in body
    assert "Teams come from Source Groups once it" in body


def facet_reset_button_hidden_from_a_scorer(client_for, se_target):
    body = client_for("referee").get(_url("entry_list", se_target)).content
    assert _url("entry_populate_from_source", se_target).encode() not in body
    assert b"source-notice" not in body


def facet_first_stage_notice_counts_missing_league_teams(client_for, public_tournament, stage):
    StageEntryFactory(stage=stage)
    for _ in range(3):
        TeamFactory(league=stage.league)
    body = client_for("host").get(_url("entry_list", stage)).content.decode()
    assert f"1 of 4 teams from {stage.league.abbrev} are entered." in body


def facet_generate_fixtures_button(client_for, public_tournament, league):
    for role, entries, frozen, shown in (
        ("host", 4, False, True),
        ("host", 1, True, False),
        ("referee", 4, False, False),
        ("host", 0, False, False),
    ):
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(entries):
            StageEntryFactory(stage=stage, frozen_at=FROZEN if frozen else None)
        body = client_for(role).get(_url("entry_list", stage)).content
        case = (role, entries, frozen)
        assert (_url("stage_generate_fixtures_confirm", stage).encode() in body) is shown, case
        if role == "host" and not entries:
            assert b'aria-describedby="generate-help"' in body, case
        else:
            assert b"generate-help" not in body, case


# --- fixtures listing --------------------------------------------------------


@pytest.fixture
def swiss_stage(public_tournament, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=1)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    return stage


def facet_list_shows_fixtures_per_round_with_unplaced_reason(client_for, swiss_stage):
    body = client_for("host").get(_url("entry_list", swiss_stage)).content.decode()
    assert "View fixtures" not in body
    assert "Fixtures \u2014 " in body
    # Frozen: the fixtures box holds the matches, the groups-and-seeds table is collapsed.
    assert body.index('id="fx-fixtures"') < body.index("Groups and seeds")
    assert "<details" in body
    assert "2 generated" in body
    assert '<h3 class="fx2-section">Round 1</h3>' in body
    for match in Match.objects.filter(stage=swiss_stage).select_related("home_team"):
        assert match.code in body
        assert match.home_team.name in body
    autoplace = _url("stage_autoplace_confirm", swiss_stage)
    assert f'href="{autoplace}?next=' in body
    assert body.count("is-unplaced") == 2  # a dashed card for each unplaced match
    kwargs = {"slug": swiss_stage.league.tournament.slug, "abbrev": swiss_stage.league.abbrev}
    assert reverse("soccer:stage_progress", kwargs={**kwargs, "pk": swiss_stage.pk}) in body


def facet_list_fixtures_hide_host_links_from_the_public(client_for, swiss_stage, public_tournament):
    publishing.set_visibility(
        public_tournament,
        Match.objects.filter(stage=swiss_stage).values_list("pk", flat=True),
        "publish",
    )
    body = client_for("referee").get(_url("entry_list", swiss_stage)).content.decode()
    assert "Fixtures · 2 matches" in body
    assert "Not scheduled yet" in body
    assert _url("stage_autoplace_confirm", swiss_stage) not in body
    assert "Open Progress" not in body


def facet_list_fixtures_leak_no_internal_match_to_the_public(
    client_for, swiss_stage, public_tournament
):
    """V8-1: the public panel is the published version: no internal match, no unpublished
    change, no hidden placeholder."""
    first, second = Match.objects.filter(stage=swiss_stage).order_by("pk")
    with unlogged_writes("test data: placeholders and a working-only change"):
        first.home_placeholder, first.away_placeholder = "Winner of SECRET1", "Loser of SECRET1"
        first.home_team = first.away_team = None
        first.hide_placeholders = True
        first.save()
        second.save()
    publishing.set_visibility(public_tournament, [first.pk], "publish")
    kept_name = second.home_team.name
    # The public gets a 404 here (core.mixins.PUBLIC_PAGES); a linked referee sees its panel.
    body = client_for("referee").get(_url("entry_list", swiss_stage)).content.decode()
    assert "Fixtures · 1 match" in body
    assert second.code not in body.split('id="fixtures"')[1]
    assert "SECRET1" not in body
    assert "Opponent to be decided" in body
    # The host still sees both, with the working values.
    host = client_for("host").get(_url("entry_list", swiss_stage)).content.decode()
    assert second.code in host and kept_name in host


def facet_list_fixtures_show_kickoff_and_field_once_placed(
    client_for, public_tournament, swiss_stage
):
    field = FieldFactory(tournament=public_tournament, name="Pitch A")
    kickoff = datetime.datetime(2099, 4, 20, 9, 30, tzinfo=datetime.UTC)
    with unlogged_writes("test data: schedule the fixtures"):
        Match.objects.filter(stage=swiss_stage).update(field=field, scheduled_start=kickoff)
    body = client_for("host").get(_url("entry_list", swiss_stage)).content.decode()
    assert "Pitch A" in body
    assert "is-unplaced" not in body
    assert "Generating fixtures only pairs the teams" not in body
    # Nothing left to place: the Auto-place button is replaced by Re-run (#376).
    assert not re.search(r">\s*Schedule automatically\s*</a>", body)
    assert "Schedule automatically again" in body


def facet_list_without_matches_has_no_fixtures_panel(client_for, entry):
    body = client_for("host").get(_url("entry_list", entry.stage)).content.decode()
    assert 'id="fixtures"' not in body
    assert "View fixtures" not in body


def facet_rescue_stage_list_has_no_fixtures_panel(client_for, entry):
    rescue = StageFactory(league=entry.stage.league, league_app="rescue", stage_type="line")
    body = client_for("host").get(_url("entry_list", rescue)).content.decode()
    assert 'id="fixtures"' not in body
    assert "Open Progress" not in body


def facet_bulk_update_409_for_a_vanished_row_keeps_the_other_submitted_values(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    gone = StageEntryFactory(stage=stage, group=1, seed=2)
    body = _bulk_body([a, gone], {a: (1, 6)})
    gone.status = StageEntry.Status.ADVANCED  # left the editable rows meanwhile
    gone.save(update_fields=["status"])
    response = host_client.post(_url("entry_bulk_update", stage), body)
    assert response.status_code == 409
    formset = response.context["bulk_formset"]
    assert [f["seed"].value() for f in formset] == ["6"]
    assert formset.management_form["TOTAL_FORMS"].value() == "1"
    a.refresh_from_db()
    assert a.seed == 1


def test_the_team_list_of_a_stage_with_one_entry(
    client_for, public_tournament, entry, host_client, league, monkeypatch, client, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_list_shows_entries_and_host_chrome,
        facet_entry_of_another_stage_404s,
        facet_form_views_reject_non_post_mutations,
        facet_create_rejects_ineligible_team,
        facet_list_shows_inline_group_and_seed_inputs_to_hosts_only,
        facet_delete_removes_entry,
        facet_reset_enters_missing_teams_idempotently,
        facet_list_without_matches_has_no_fixtures_panel,
        facet_rescue_stage_list_has_no_fixtures_panel,
        facet_status_flip_takes_the_stage_lock,
    )


def test_the_team_list_of_a_frozen_stage(host_client, frozen_entry, client, host):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_list_has_no_inline_inputs_once_frozen,
        facet_bulk_update_refuses_a_frozen_stage,
        facet_delete_refused_on_a_frozen_stage,
        facet_withdraw_works_after_freeze_and_is_audited,
        facet_reset_blocked_on_a_frozen_stage,
    )


def test_the_team_list_of_a_stage_with_generated_fixtures(
    host_client, entry, swiss_stage, client_for, public_tournament, client, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_remove_button_is_offered_only_before_the_stage_is_frozen,
        facet_list_shows_fixtures_per_round_with_unplaced_reason,
        facet_list_fixtures_hide_host_links_from_the_public,
        facet_list_fixtures_leak_no_internal_match_to_the_public,
        facet_list_fixtures_show_kickoff_and_field_once_placed,
    )


def test_the_team_list_of_a_seeded_stage(client_for, se_target):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_reset_button_and_source_notice_shown_to_host_for_a_seeded_stage,
        facet_reset_button_hidden_from_a_scorer,
    )


def test_stage_entries_are_created_edited_withdrawn_and_unfrozen(
    client, tournament, client_for, public_tournament, league, host_client, stage, host
):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_stage_actions_are_offered_only_on_soccer_stages,
        facet_stage_of_another_league_404s,
        facet_create_adds_entry_and_is_audited,
        facet_bulk_update_writes_only_changed_rows_and_logs_them,
        facet_bulk_update_can_clear_a_value,
        facet_bulk_update_without_changes_says_so,
        facet_bulk_update_reports_a_concurrent_edit_and_writes_nothing,
        facet_bulk_update_does_not_conflict_on_an_untouched_row_edited_meanwhile,
        facet_bulk_update_warns_about_duplicate_seeds_but_saves,
        facet_bulk_update_rejects_bad_numbers_and_foreign_ids,
        facet_delete_refused_when_the_team_has_a_reported_match,
        facet_delete_confirm_says_what_goes,
        facet_status_flip,
        facet_withdraw_page_lists_open_matches_and_changes_nothing,
        facet_withdraw_question_for_the_pop_up_is_the_pages_question,
        facet_withdraw_question_for_a_team_no_longer_active_sends_the_pop_up_to_the_page,
        facet_unfreeze_get_confirms_without_mutating,
        facet_unfreeze_clears_frozen_at_with_one_audit_row_per_entry,
        facet_unfreeze_deletes_matches_and_rounds,
        facet_unfreeze_with_nothing_frozen_is_a_noop,
        facet_first_stage_notice_counts_missing_league_teams,
        facet_generate_fixtures_button,
        facet_bulk_update_409_for_a_vanished_row_keeps_the_other_submitted_values,
    )
