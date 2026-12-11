"""Swiss rounds planned ahead as pairing-pending rows, then filled when paired (#378)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import StageRound
from soccer.fixtures import (
    DELETED_ROW_COUNT_ATTR,
    NEEDS_SLOT_COUNT_ATTR,
    UNASSIGNED_REFEREE_COUNT_ATTR,
    FixtureGenerationError,
    discard_unpaired_rounds,
    generate_swiss_round,
    plan_fixtures,
    previous_round_status,
)
from soccer.models import STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.schedule import autoplace as scheduling
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
)
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, slot_25
from soccer.tests.swiss_fixtures_helpers import _play
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _swiss(n, rounds=3):
    return make_soccer_stage(STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds)


def _rows(stage, index):
    return list(Match.objects.filter(stage=stage, stage_round__index=index).order_by("sequence"))


def test_round_one_plans_the_later_rounds_as_pairing_pending_rows():
    stage, _ = _swiss(4)

    round_ = generate_swiss_round(stage)

    assert round_.paired_at is not None
    assert [
        r.paired_at is None for r in StageRound.objects.filter(stage=stage).order_by("index")
    ] == [
        False,
        True,
        True,
    ]
    for index in (2, 3):
        rows = _rows(stage, index)
        assert len(rows) == 2
        assert all(m.is_pairing_pending and not m.is_bye for m in rows)
        assert {m.home_placeholder for m in rows} == {f"Round {index} pairing"}
    # The next round to generate is the first one that is not paired.
    assert previous_round_status(stage, 3).state == "none"  # round 2 is not paired yet


def test_a_planned_swiss_stage_is_placed_before_round_one_is_played_and_pairing_keeps_times():
    stage, _ = _swiss(4)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    generate_swiss_round(stage)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 6 and report.unplaced == []
    round_two_before = {m.pk: (m.scheduled_start, m.field_id) for m in _rows(stage, 2)}
    assert all(start is not None for start, _ in round_two_before.values())
    # Round 2 is after the whole of round 1; round 3 after round 2.
    assert min(s for s, _ in round_two_before.values()) >= max(
        m.scheduled_start + datetime.timedelta(minutes=25) for m in _rows(stage, 1)
    )

    _play(StageRound.objects.get(stage=stage, index=1))
    generated = generate_swiss_round(stage)

    assert generated.index == 2
    after = _rows(stage, 2)
    assert {m.pk: (m.scheduled_start, m.field_id) for m in after} == round_two_before
    assert all(not m.is_pairing_pending for m in after)
    assert Match.objects.filter(stage=stage).count() == 6
    # The referees that were assigned to the planned rows are still there.
    assert MatchReferee.objects.filter(match__in=after).count() == 2


def test_the_top_pairing_takes_the_first_slot_or_the_feature_table():
    stage, _ = _swiss(4)
    tournament = stage.league.tournament
    slot_25(tournament)
    first = open_field(tournament, name="Table 1", short_name="T1")
    featured = open_field(tournament, name="Table 2", short_name="T2")
    featured.feature_table = True
    with unlogged_writes("test data: mark the feature table"):
        featured.save()
    generate_swiss_round(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=0)
    _play(StageRound.objects.get(stage=stage, index=1))
    planned = {m.pk: m for m in _rows(stage, 2)}
    in_order = sorted(planned.values(), key=lambda m: (m.scheduled_start, m.field.name))

    generate_swiss_round(stage)

    top = Match.objects.get(pk=next(m.pk for m in planned.values() if m.field_id == featured.pk))
    assert top.field_id == featured.pk
    # The top two teams by rank (the winners of round 1) meet on the feature table.
    ranked_first = Match.objects.filter(stage=stage, stage_round__index=1).order_by("sequence")
    winners = {
        m.home_team_id if m.home_goals > m.away_goals else m.away_team_id for m in ranked_first
    }
    assert {top.home_team_id, top.away_team_id} == winners
    assert in_order[0].field_id in (first.pk, featured.pk)


def test_odd_team_count_creates_a_bye_row_when_the_round_is_paired():
    stage, _ = _swiss(5)
    generate_swiss_round(stage)
    assert [m.is_bye for m in _rows(stage, 1)].count(True) == 1
    assert [m.is_bye for m in _rows(stage, 2)] == [False, False]
    _play(StageRound.objects.get(stage=stage, index=1))

    generate_swiss_round(stage)

    rows = _rows(stage, 2)
    assert [m.is_bye for m in rows].count(True) == 1
    assert rows[-1].is_bye and rows[-1].sequence == Match.objects.filter(stage=stage).count()


def test_a_dropout_deletes_the_surplus_planned_row_and_logs_it():
    stage, _ = _swiss(6)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    entry = stage.entries.order_by("-id").first()
    with unlogged_writes("test data: a team drops out"):
        entry.status = "withdrawn"
        entry.save()
    surplus_pk = _rows(stage, 2)[-1].pk
    # 5 active teams: 2 pairings and a bye; 3 planned rows, so one is surplus.
    before = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Match), action=LogEntry.Action.DELETE
    ).count()

    round_ = generate_swiss_round(stage)

    assert getattr(round_, DELETED_ROW_COUNT_ATTR) == 1
    assert not Match.objects.filter(pk=surplus_pk).exists()
    assert (
        LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(Match), action=LogEntry.Action.DELETE
        ).count()
        == before + 1
    )


def test_missing_planned_rows_are_created_without_a_time_and_reported():
    stage, _ = _swiss(4)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    with unlogged_writes("test data: a planned row disappears"):
        _rows(stage, 2)[-1].delete()

    round_ = generate_swiss_round(stage)

    assert getattr(round_, NEEDS_SLOT_COUNT_ATTR) == 1
    rows = _rows(stage, 2)
    assert len(rows) == 2 and sum(m.scheduled_start is None for m in rows) >= 1


def test_discarding_unpaired_rounds_removes_them_one_entry_each():
    stage, _ = _swiss(4)
    generate_swiss_round(stage)

    assert discard_unpaired_rounds(stage) == 4
    assert StageRound.objects.filter(stage=stage).count() == 1
    assert Match.objects.filter(stage=stage).count() == 2


def _lower_cap(stage, rounds):
    with unlogged_writes("test data: an organizer lowered swiss_rounds"):
        stage.soccer_config.swiss_rounds = rounds
        stage.soccer_config.save()


def test_pairing_respects_a_lowered_swiss_rounds_cap():
    stage, _ = _swiss(4, rounds=3)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    _lower_cap(stage, 2)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=2))

    with pytest.raises(FixtureGenerationError, match="configured maximum"):
        generate_swiss_round(stage)

    assert not StageRound.objects.filter(stage=stage, index=3, paired_at__isnull=False).exists()


def test_lowering_the_cap_in_the_stage_form_deletes_the_planned_rounds_above_it(
    host_client, league
):
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, league=league, swiss_rounds=3)
    generate_swiss_round(stage)
    round_three = [m.pk for m in _rows(stage, 3)]
    before = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Match), action=LogEntry.Action.DELETE
    ).count()

    response = host_client.post(
        reverse(
            "tournament:stage_edit",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        ),
        {"name": stage.name, "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 2},
    )

    assert response.status_code == 302
    assert not StageRound.objects.filter(stage=stage, index=3).exists()
    assert not Match.objects.filter(pk__in=round_three).exists()
    assert StageRound.objects.filter(stage=stage, index=2).exists()
    assert LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Match), action=LogEntry.Action.DELETE
    ).count() == before + len(round_three)


def _conflicted_referee_on_round_two(stage):
    """A referee on a planned round-2 row who has a conflict with every team of the stage."""
    referee = eligible_referee(stage.league)
    for entry in stage.entries.all():
        RefereeTeamConflictFactory(referee=referee, team=entry.team)
    row = _rows(stage, 2)[0]
    with unlogged_writes("test data: a referee on a planned row"):
        row.scheduled_start = at(stage.league.tournament, 9)
        row.save()
        MatchRefereeFactory(match=row, referee=referee)
    return referee, row


def test_a_referee_removed_for_a_conflict_when_pairing_fills_a_row_is_counted():
    stage, _ = _swiss(4)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    _, row = _conflicted_referee_on_round_two(stage)

    round_ = generate_swiss_round(stage)

    assert getattr(round_, UNASSIGNED_REFEREE_COUNT_ATTR) == 1
    assert not MatchReferee.objects.filter(match=row).exists()


def test_the_pairing_flash_names_the_referee_taken_off_a_row(host_client, league):
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, league=league, swiss_rounds=3)
    generate_swiss_round(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    _conflicted_referee_on_round_two(stage)
    url = reverse(
        "tournament:stage_next_round",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )

    response = host_client.post(
        url, {"fingerprint": plan_fixtures(stage).fingerprint()}, follow=True
    )

    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert any("1 referee was unassigned (conflict of interest" in t for t in texts), texts
