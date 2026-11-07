"""StageEntry list / CRUD / withdraw / bulk copy / unfreeze views."""

import datetime
import re

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.models import League, StaffGrant, StageEntry, StageRound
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
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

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


@pytest.mark.parametrize(
    ("name", "method", "per_entry"),
    [
        ("entry_create", "get", False),
        ("entry_bulk_update", "post", False),
        ("entry_delete", "get", True),
        ("entry_withdraw", "post", True),
        ("entry_activate", "post", True),
        ("entry_copy_from_league", "post", False),
        ("stage_unfreeze", "get", False),
        ("stage_unfreeze", "post", False),
    ],
)
def test_host_only_endpoints(client_for, public_tournament, entry, name, method, per_entry):
    url = _url(name, entry.stage, entry if per_entry else None)
    assert_access(client_for, url, method=method, anon="login", viewer=403, scorer=403)
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE


def test_list_visibility(client_for, entry):
    assert_access(client_for, _url("entry_list", entry.stage), anon=404, viewer=200, scorer=200)


@pytest.mark.parametrize(("role", "chrome"), [("anon", False), ("scorer", False), ("host", True)])
def test_list_shows_entries_and_host_chrome(client_for, public_tournament, entry, role, chrome):
    body = client_for(role).get(_url("entry_list", entry.stage)).content
    assert b"Entered" in body
    assert (b"Add team" in body) is chrome
    assert (b"Copy all teams" in body) is chrome


@pytest.mark.parametrize("app", ["soccer", "rescue"])
@pytest.mark.parametrize("frozen", [False, True])
def test_stage_actions_are_offered_only_on_soccer_stages(client, tournament, app, frozen):
    # StageActionView is soccer-only: on a rescue stage both buttons would lead to a 404.
    league_type = League.Type.SOCCER if app == "soccer" else League.Type.RESCUE
    league = LeagueFactory(tournament=tournament, abbrev="XX", league_type=league_type)
    stage = StageFactory(league=league, league_app=app)
    StageEntryFactory(
        stage=stage, team=TeamFactory(league=league), frozen_at=FROZEN if frozen else None
    )
    # bulk_create skips Match.save(), which needs soccer scoring and fails in a rescue league.
    with unlogged_writes("test data: a match in a non-soccer league"):
        Match.objects.bulk_create([Match(stage=stage, sequence=1, status=Match.Status.SCHEDULED)])
    committee = UserFactory()
    StaffGrant.objects.create(user=committee, tournament=tournament, role=f"{app}.committee")
    client.force_login(committee)

    body = client.get(_url("entry_list", stage)).content.decode()

    action = "stage_autoplace_confirm" if frozen else "stage_generate_fixtures_confirm"
    assert (_url(action, stage) in body) is (app == "soccer")


def test_list_empty_state_uses_team_wording(client, public_tournament, stage):
    body = client.get(_url("entry_list", stage)).content
    assert b"Fixtures \xe2\x80\x94 " in body
    assert b"Teams &amp; fixtures" not in body
    assert b"No teams yet." in body


def test_stage_of_another_league_404s(client, public_tournament, league):
    foreign = StageFactory(league=LeagueFactory(tournament=public_tournament, abbrev="VIS"))
    url = reverse(
        "tournament:entry_list",
        kwargs={"slug": public_tournament.slug, "abbrev": league.abbrev, "pk": foreign.pk},
    )
    assert client.get(url).status_code == 404


@pytest.mark.parametrize(
    ("name", "method"),
    [
        ("entry_delete", "post"),
        ("entry_withdraw", "post"),
        ("entry_activate", "post"),
    ],
)
def test_entry_of_another_stage_404s(host_client, league, entry, name, method):
    other_stage = StageFactory(league=league)
    assert getattr(host_client, method)(_url(name, other_stage, entry)).status_code == 404
    entry.refresh_from_db()
    assert entry.status == StageEntry.Status.ACTIVE


@pytest.mark.parametrize("name", ["entry_create", "entry_bulk_update"])
@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_form_views_reject_non_post_mutations(host_client, entry, name, method):
    # ProcessFormView.put delegates to post, which would skip the freeze gate.
    url = _url(name, entry.stage)
    team = TeamFactory(league=entry.stage.league)
    response = getattr(host_client, method)(
        url, data=f"team={team.pk}&group=9&seed=9", content_type="application/x-www-form-urlencoded"
    )
    assert response.status_code == 405
    entry.refresh_from_db()
    assert entry.group != 9
    assert StageEntry.objects.count() == 1


# --- create / edit / delete ------------------------------------------------


def test_create_adds_entry_and_is_audited(host_client, stage):
    team = TeamFactory(league=stage.league)
    response = host_client.post(_url("entry_create", stage), {"team": team.pk})
    assert response.url == _url("entry_list", stage)
    created = StageEntry.objects.get(stage=stage, team=team)
    assert _entry_log(created, LogEntry.Action.CREATE).count() == 1


@pytest.mark.parametrize("case", ["other_league", "already_entered"])
def test_create_rejects_ineligible_team(host_client, entry, case):
    stage = entry.stage
    if case == "already_entered":
        team = entry.team
    else:
        team = TeamFactory(league=LeagueFactory(tournament=stage.league.tournament))
    response = host_client.post(_url("entry_create", stage), {"team": team.pk})
    assert response.status_code == 400
    assert StageEntry.objects.count() == 1


def _bulk_body(entries, edits=None, orig=None):
    """POST body of the inline form for ``entries``; ``edits`` maps entry -> (group, seed)."""
    edits = edits or {}
    body = {
        "form-TOTAL_FORMS": str(len(entries)),
        "form-INITIAL_FORMS": str(len(entries)),
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
    }
    for i, entry in enumerate(entries):
        group, seed = edits.get(entry, (entry.group, entry.seed))
        o_group, o_seed = (orig or {}).get(entry, (entry.group, entry.seed))
        body.update(
            {
                f"form-{i}-id": str(entry.pk),
                f"form-{i}-group": "" if group is None else str(group),
                f"form-{i}-seed": "" if seed is None else str(seed),
                f"form-{i}-orig_group": "" if o_group is None else str(o_group),
                f"form-{i}-orig_seed": "" if o_seed is None else str(o_seed),
            }
        )
    return body


def test_list_shows_inline_group_and_seed_inputs_to_hosts_only(client_for, entry):
    host_body = client_for("host").get(_url("entry_list", entry.stage)).content.decode()
    assert "Save groups and seeds" in host_body
    assert 'name="form-0-group"' in host_body
    assert _url("entry_bulk_update", entry.stage) in host_body
    scorer_body = client_for("scorer").get(_url("entry_list", entry.stage)).content.decode()
    assert "Save groups and seeds" not in scorer_body
    assert 'name="form-0-group"' not in scorer_body


def test_list_has_no_inline_inputs_once_frozen(host_client, frozen_entry):
    body = host_client.get(_url("entry_list", frozen_entry.stage)).content.decode()
    assert "Save groups and seeds" not in body
    assert 'name="form-0-group"' not in body


def test_bulk_update_writes_only_changed_rows_and_logs_them(host_client, stage):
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


def test_bulk_update_can_clear_a_value(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    host_client.post(_url("entry_bulk_update", stage), _bulk_body([a], {a: (None, 1)}))
    a.refresh_from_db()
    assert (a.group, a.seed) == (None, 1)


def test_bulk_update_without_changes_says_so(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    response = host_client.post(_url("entry_bulk_update", stage), _bulk_body([a]), follow=True)
    assert "No changes to save." in _messages(response)
    assert not _entry_log(a, LogEntry.Action.UPDATE).exists()


def test_bulk_update_reports_a_concurrent_edit_and_writes_nothing(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    page_values = {a: (1, 1), b: (1, 2)}
    StageEntry.objects.filter(pk=b.pk).update(seed=9)  # someone else saved meanwhile
    body = _bulk_body([a, b], {a: (1, 5), b: (1, 3)}, orig=page_values)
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
    # Its "original" is now the stored value, so saving again is an explicit overwrite.
    assert forms[b.pk]["orig_seed"].value() == "9"
    assert forms[a.pk]["orig_seed"].value() == "1"
    body2 = _bulk_body([a, b], {a: (1, 5), b: (1, 3)}, orig={a: (1, 1), b: (1, 9)})
    assert host_client.post(_url("entry_bulk_update", stage), body2).status_code == 302
    b.refresh_from_db()
    assert b.seed == 3


def test_bulk_update_does_not_conflict_on_an_untouched_row_edited_meanwhile(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    with unlogged_writes("test data: a concurrent edit of one row"):
        StageEntry.objects.filter(pk=b.pk).update(seed=9)
    body = _bulk_body([a, b], {a: (1, 5)}, orig={a: (1, 1), b: (1, 2)})
    # b is submitted with its old values: not a host edit, so it is left alone.
    response = host_client.post(_url("entry_bulk_update", stage), body)
    assert response.status_code == 302
    a.refresh_from_db()
    b.refresh_from_db()
    assert (a.seed, b.seed) == (5, 9)


def test_bulk_update_warns_about_duplicate_seeds_but_saves(host_client, stage):
    a = StageEntryFactory(stage=stage, group=1, seed=1)
    b = StageEntryFactory(stage=stage, group=1, seed=2)
    response = host_client.post(
        _url("entry_bulk_update", stage), _bulk_body([a, b], {b: (1, 1)}), follow=True
    )
    assert any("share a seed" in m for m in _messages(response))
    b.refresh_from_db()
    assert b.seed == 1


def test_bulk_update_refuses_a_frozen_stage(host_client, frozen_entry):
    entry = frozen_entry
    body = _bulk_body([entry], {entry: (4, 4)})
    response = host_client.post(_url("entry_bulk_update", entry.stage), body, follow=True)
    assert any("locked" in m for m in _messages(response))
    entry.refresh_from_db()
    assert (entry.group, entry.seed) == (None, None)


def test_bulk_update_rejects_bad_numbers_and_foreign_ids(host_client, stage, league):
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


def test_delete_removes_entry(host_client, entry):
    assert host_client.post(_url("entry_delete", entry.stage, entry)).status_code == 302
    assert not StageEntry.objects.filter(pk=entry.pk).exists()


def test_delete_refused_on_a_frozen_stage(host_client, frozen_entry):
    response = host_client.post(_url("entry_delete", frozen_entry.stage, frozen_entry))
    assert response.status_code == 200
    # The static warning always says "Withdraw"; pin the tailored refusal instead.
    assert "Remove is unavailable" in response.context["delete_error"]
    assert StageEntry.objects.filter(pk=frozen_entry.pk).exists()


def test_delete_confirm_on_a_frozen_stage_shows_the_refusal_not_the_warning(
    host_client, frozen_entry
):
    response = host_client.get(_url("entry_delete", frozen_entry.stage, frozen_entry))
    body = response.content.decode()
    assert response.status_code == 200
    assert "Remove is unavailable" in body
    assert "has no fixtures yet" not in body
    assert "btn-danger" not in body


def test_delete_confirm_says_what_goes(host_client, stage):
    entry = StageEntryFactory(stage=stage, group=2, seed=3)
    body = host_client.get(_url("entry_delete", stage, entry)).content.decode()
    assert "Nothing else is deleted" in body
    assert "stays in" in body
    assert "group 2 and seed 3" in body


def test_delete_refused_when_the_team_has_a_reported_match(host_client, stage):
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


def test_remove_button_is_offered_only_before_the_stage_is_frozen(host_client, entry, swiss_stage):
    remove = _url("entry_delete", entry.stage, entry)
    assert remove in host_client.get(_url("entry_list", entry.stage)).content.decode()
    body = host_client.get(_url("entry_list", swiss_stage)).content.decode()
    assert ">Remove</a>" not in body
    assert "Withdraw" in body


def test_delete_rejects_http_delete(host_client, entry):
    assert host_client.delete(_url("entry_delete", entry.stage, entry)).status_code == 405
    assert StageEntry.objects.filter(pk=entry.pk).exists()


# --- withdraw / activate ----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "start", "end"),
    [
        ("entry_withdraw", StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN),
        ("entry_activate", StageEntry.Status.WITHDRAWN, StageEntry.Status.ACTIVE),
        # Pipeline-owned statuses are never overwritten from the UI.
        ("entry_withdraw", StageEntry.Status.ADVANCED, StageEntry.Status.ADVANCED),
    ],
)
def test_status_flip(host_client, stage, name, start, end):
    entry = StageEntryFactory(stage=stage, status=start)
    assert host_client.post(_url(name, stage, entry)).status_code == 302
    entry.refresh_from_db()
    assert entry.status == end


def test_withdraw_works_after_freeze_and_is_audited(host_client, frozen_entry):
    host_client.post(_url("entry_withdraw", frozen_entry.stage, frozen_entry))
    frozen_entry.refresh_from_db()
    assert frozen_entry.status == StageEntry.Status.WITHDRAWN
    last_update = _entry_log(frozen_entry, LogEntry.Action.UPDATE).order_by("-pk").first()
    assert "status" in last_update.changes


def test_status_flip_takes_the_stage_lock(host_client, entry, monkeypatch):
    calls = []
    original = stage_entry_views._lock_stage_for_write

    def spy(stage):
        calls.append(stage.pk)
        return original(stage)

    monkeypatch.setattr(stage_entry_views, "_lock_stage_for_write", spy)
    host_client.post(_url("entry_withdraw", entry.stage, entry))
    assert calls == [entry.stage.pk]


# --- bulk copy -------------------------------------------------------------


def test_bulk_copy_enters_missing_teams_idempotently(host_client, entry):
    stage = entry.stage
    for _ in range(3):
        TeamFactory(league=stage.league)
    assert host_client.post(_url("entry_copy_from_league", stage)).status_code == 302
    assert stage.entries.count() == 4
    host_client.post(_url("entry_copy_from_league", stage))
    assert stage.entries.count() == 4


def test_bulk_copy_blocked_on_a_frozen_stage(host_client, frozen_entry):
    TeamFactory(league=frozen_entry.stage.league)
    host_client.post(_url("entry_copy_from_league", frozen_entry.stage))
    assert frozen_entry.stage.entries.count() == 1


def test_bulk_copy_ignores_conflicts(host_client, stage, monkeypatch):
    # Safety net for a racing manual create where the stage lock is weaker (SQLite).
    recorded = {}
    original = StageEntry.objects.bulk_create

    def spy(entries, **kwargs):
        recorded.update(kwargs)
        return original(entries, **kwargs)

    monkeypatch.setattr(StageEntry.objects, "bulk_create", spy)
    TeamFactory(league=stage.league)
    host_client.post(_url("entry_copy_from_league", stage))
    assert recorded.get("ignore_conflicts") is True


# --- unfreeze --------------------------------------------------------------


def test_unfreeze_get_confirms_without_mutating(host_client, stage):
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_round_robin(stage)
    response = host_client.get(_url("stage_unfreeze", stage))
    assert b"destructive" in response.content
    assert b"Yes, unlock the team list" in response.content
    assert b"6 match" in response.content
    assert stage.entries.filter(frozen_at__isnull=False).count() == 4


def test_unfreeze_clears_frozen_at_with_one_audit_row_per_entry(host_client, host, stage):
    entries = [StageEntryFactory(stage=stage, frozen_at=FROZEN) for _ in range(2)]
    response = host_client.post(_url("stage_unfreeze", stage), follow=True)
    assert any("Unfroze 2 entry/entries." in m for m in _messages(response))
    for entry in entries:
        entry.refresh_from_db()
        assert entry.frozen_at is None
        (log,) = _entry_log(entry, LogEntry.Action.UPDATE)
        assert log.actor == host
        old_value, new_value = log.changes_dict["frozen_at"]
        assert new_value in (None, "None")
        assert old_value not in (None, "None")


def test_unfreeze_deletes_matches_and_rounds(host_client, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    response = host_client.post(_url("stage_unfreeze", stage), follow=True)
    assert not Match.objects.filter(stage=stage).exists()
    assert not StageRound.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()
    assert any("4" in m and "2 match" in m for m in _messages(response))


@pytest.mark.parametrize("with_entry", [True, False])
def test_unfreeze_with_nothing_frozen_is_a_noop(host_client, stage, with_entry):
    if with_entry:
        StageEntryFactory(stage=stage)
    response = host_client.post(_url("stage_unfreeze", stage), follow=True)
    assert any("Nothing to unlock on this stage." in m for m in _messages(response))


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


def test_populate_button_shown_to_host_for_seeded_se_stage(client_for, se_target):
    body = client_for("host").get(_url("entry_list", se_target)).content
    assert _url("entry_populate_from_source", se_target).encode() in body
    assert b"Populate from" in body
    assert b"Source Groups" in body


def _no_seed_source(stage):
    with unlogged_writes("test data: drop the seed source"):
        SoccerStageConfig.objects.filter(stage=stage).update(seed_source_stage=None)


def _make_round_robin(stage):
    with unlogged_writes("test data: change the stage type"):
        type(stage).objects.filter(pk=stage.pk).update(stage_type="round_robin")
        SoccerStageConfig.objects.filter(stage=stage).update(se_bracket_size=None, rr_legs=1)


def _add_match(stage):
    MatchFactory(stage=stage)


@pytest.mark.parametrize(
    ("role", "tweak"),
    [
        ("host", _no_seed_source),
        ("host", _make_round_robin),
        ("scorer", None),
    ],
)
def test_populate_button_hidden(client_for, se_target, role, tweak):
    if tweak:
        tweak(se_target)
    body = client_for(role).get(_url("entry_list", se_target)).content
    assert _url("entry_populate_from_source", se_target).encode() not in body


def _add_entry(stage):
    StageEntryFactory(stage=stage)


@pytest.mark.parametrize(
    ("role", "tweaks", "reason"),
    [
        ("host", [_no_seed_source], b"has no seed source stage"),
        # Once teams are in or fixtures exist the stage is past populating: no banner.
        ("host", [_no_seed_source, _add_entry], None),
        ("host", [_no_seed_source, _add_match], None),
        ("host", [_add_match], None),
        ("host", [_make_round_robin], None),
        ("scorer", [_no_seed_source], None),
        ("host", [], None),
    ],
)
def test_populate_unavailable_reason_shown_to_hosts_on_se_stages(
    client_for, se_target, role, tweaks, reason
):
    # Only a host on an empty single-elim stage could expect the button, so only
    # they get told why it is missing.
    for tweak in tweaks:
        tweak(se_target)
    body = client_for(role).get(_url("entry_list", se_target)).content
    assert (b"Populate from source unavailable" in body) is (reason is not None)
    if reason:
        assert reason in body


def test_populate_button_disabled_with_reason_once_matches_exist(client_for, se_target):
    _add_match(se_target)
    body = client_for("host").get(_url("entry_list", se_target)).content.decode()
    assert "Populate from" in body
    assert 'aria-describedby="populate-help"' in body
    assert 'id="populate-help"' in body


def test_frozen_stage_shows_disabled_add_and_copy_with_reason(client_for, frozen_entry):
    body = client_for("host").get(_url("entry_list", frozen_entry.stage)).content.decode()
    assert body.count('aria-describedby="frozen-help"') == 2
    assert 'id="frozen-help"' in body
    assert _url("entry_create", frozen_entry.stage) not in body


@pytest.mark.parametrize(
    ("role", "entries", "frozen", "shown"),
    [
        ("host", 4, False, True),
        ("host", 1, True, False),
        ("scorer", 4, False, False),
        ("host", 0, False, False),
    ],
)
def test_generate_fixtures_button(
    client_for, public_tournament, league, role, entries, frozen, shown
):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    for _ in range(entries):
        StageEntryFactory(stage=stage, frozen_at=FROZEN if frozen else None)
    body = client_for(role).get(_url("entry_list", stage)).content
    assert (_url("stage_generate_fixtures_confirm", stage).encode() in body) is shown
    if role == "host" and not entries:
        assert b'aria-describedby="generate-help"' in body
    else:
        assert b"generate-help" not in body


# --- fixtures listing --------------------------------------------------------


@pytest.fixture
def swiss_stage(public_tournament, league):
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=stage)
    generate_swiss_round(stage)
    return stage


def test_list_shows_fixtures_per_round_with_unplaced_reason(client_for, swiss_stage):
    body = client_for("host").get(_url("entry_list", swiss_stage)).content.decode()
    assert "View fixtures" not in body
    assert "Fixtures \u2014 " in body
    # Frozen: the fixtures panel comes first, the team list is collapsed.
    assert body.index('id="fixtures"') < body.index("Teams \u00b7 4 (team list locked)")
    assert "<details" in body
    assert "Fixtures · 2 matches" in body
    assert "<span>Round 1</span>" in body
    for match in Match.objects.filter(stage=swiss_stage).select_related("home_team"):
        assert match.code in body
        assert match.home_team.name in body
    assert "no time or field yet" in body
    autoplace = _url("stage_autoplace_confirm", swiss_stage)
    assert f'Not scheduled; <a href="{autoplace}">run Schedule automatically</a>' in body
    assert body.count(">Not scheduled</span>") == 2  # the status pill of each match
    kwargs = {"slug": swiss_stage.league.tournament.slug, "abbrev": swiss_stage.league.abbrev}
    assert reverse("soccer:stage_progress", kwargs={**kwargs, "pk": swiss_stage.pk}) in body


def test_list_fixtures_hide_host_links_from_the_public(client_for, swiss_stage):
    body = client_for("anon").get(_url("entry_list", swiss_stage)).content.decode()
    assert "Fixtures · 2 matches" in body
    assert "Not scheduled yet" in body
    assert _url("stage_autoplace_confirm", swiss_stage) not in body
    assert "Open Progress" not in body


def test_list_fixtures_show_kickoff_and_field_once_placed(
    client_for, public_tournament, swiss_stage
):
    field = FieldFactory(tournament=public_tournament, name="Pitch A")
    kickoff = datetime.datetime(2099, 4, 20, 9, 30, tzinfo=datetime.UTC)
    with unlogged_writes("test data: schedule the fixtures"):
        Match.objects.filter(stage=swiss_stage).update(field=field, scheduled_start=kickoff)
    body = client_for("host").get(_url("entry_list", swiss_stage)).content.decode()
    assert "Pitch A" in body
    assert "Not scheduled" not in body
    assert "no time or field yet" not in body
    # Nothing left to place: the Auto-place button is replaced by Re-run (#376).
    assert not re.search(r">\s*Schedule automatically\s*</a>", body)
    assert "Schedule automatically again" in body


def test_list_without_matches_has_no_fixtures_panel(client_for, entry):
    body = client_for("host").get(_url("entry_list", entry.stage)).content.decode()
    assert 'id="fixtures"' not in body
    assert "View fixtures" not in body


def test_rescue_stage_list_has_no_fixtures_panel(client_for, entry):
    rescue = StageFactory(league=entry.stage.league, league_app="rescue", stage_type="line")
    body = client_for("host").get(_url("entry_list", rescue)).content.decode()
    assert 'id="fixtures"' not in body
    assert "Open Progress" not in body


def test_bulk_update_409_for_a_vanished_row_keeps_the_other_submitted_values(host_client, stage):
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
