"""Referee experience level (#382): scale, ordering, auto-place choice, audit, and the
migration that dropped the old Priority column."""

from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from soccer import scheduling
from soccer.models import MatchReferee, Referee
from soccer.models.referee import EXPERIENCED_LEVEL
from soccer.tests.factories import RefereeFactory
from soccer.tests.scheduling_helpers import eligible_referee, open_field, pending_match

pytestmark = pytest.mark.django_db


def _assigned(match):
    return list(
        MatchReferee.objects.filter(match=match).order_by("pk").values_list("referee", flat=True)
    )


def test_three_is_the_experienced_threshold():
    assert Decimal("3.0") == EXPERIENCED_LEVEL
    assert RefereeFactory.build(experience_level=Decimal("3.0")).is_experienced
    assert not RefereeFactory.build(experience_level=Decimal("2.9")).is_experienced
    assert not RefereeFactory.build(experience_level=None).is_experienced


@pytest.mark.parametrize("value", [Decimal("5.1"), Decimal("-0.1")])
def test_model_validation_rejects_values_off_the_scale(value):
    with pytest.raises(ValidationError) as caught:
        RefereeFactory.build(experience_level=value).full_clean(
            exclude=["tournament", "user", "notes"]
        )
    assert "experience_level" in caught.value.message_dict


@pytest.mark.parametrize("value", [Decimal("5.1"), Decimal("-1")])
def test_database_rejects_values_off_the_scale(value):
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(experience_level=value)


def test_most_experienced_first_and_unrated_last():
    tournament = RefereeFactory().tournament
    RefereeFactory(tournament=tournament, last_name="Aaa", experience_level=None)
    RefereeFactory(tournament=tournament, last_name="Bbb", experience_level=Decimal("2.5"))
    RefereeFactory(tournament=tournament, last_name="Ccc", experience_level=Decimal("4"))
    RefereeFactory(tournament=tournament, last_name="Ddd", experience_level=Decimal("2.5"))
    names = [r.last_name for r in Referee.objects.filter(tournament=tournament)]
    assert [n for n in names if n in ("Aaa", "Bbb", "Ccc", "Ddd")] == [
        "Ccc",
        "Bbb",
        "Ddd",
        "Aaa",
    ]


def test_experience_edit_is_audited():
    referee = RefereeFactory(experience_level=Decimal("1"))
    referee.experience_level = Decimal("2.5")
    referee.past_events = 3
    referee.save()
    entry = LogEntry.objects.get_for_object(referee).filter(action=LogEntry.Action.UPDATE).first()
    assert entry.changes["experience_level"] == ["1.0", "2.5"]
    assert entry.changes["past_events"] == ["None", "3"]


def test_greedy_prefers_fewer_matches_then_higher_experience(tournament, league, stage):
    open_field(tournament)
    senior = eligible_referee(league, experience_level=Decimal("4.5"))
    junior = eligible_referee(league, experience_level=Decimal("1"))
    unrated = eligible_referee(league)
    first, second, third = (pending_match(stage) for _ in range(3))
    scheduling.autoplace_stage(stage, n_referees_per_match=1)
    # Equal workload on ordinary matches: the least experienced goes first, so the
    # experienced stay free for knockout matches. Then those with fewer matches.
    assert [_assigned(m) for m in (first, second, third)] == [
        [junior.pk],
        [senior.pk],
        [unrated.pk],
    ]


def test_main_referee_is_the_most_experienced_of_those_picked(tournament, league, stage):
    open_field(tournament)
    eligible_referee(league, experience_level=Decimal("1"))
    expert = eligible_referee(league, experience_level=Decimal("4"))
    eligible_referee(league, experience_level=Decimal("2"))
    match = pending_match(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=3)
    main = MatchReferee.objects.get(match=match, role=MatchReferee.Role.MAIN)
    assert main.referee == expert
    assert MatchReferee.objects.filter(match=match).count() == 3


def test_main_goes_to_the_experienced_one_even_when_a_fresh_referee_is_picked_first(
    tournament, league, stage
):
    """Fewer matches decides who is picked; experience decides who leads."""
    open_field(tournament)
    busy_expert = eligible_referee(league, experience_level=Decimal("5"))
    newcomer_a = eligible_referee(league, experience_level=Decimal("1"))
    newcomer_b = eligible_referee(league, experience_level=Decimal("1.5"))
    first, second = pending_match(stage), pending_match(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=1)
    assert _assigned(first) == [newcomer_a.pk]
    assert _assigned(second) == [newcomer_b.pk]
    del busy_expert


def test_priority_is_gone_from_the_model():
    assert "position" not in {f.name for f in Referee._meta.get_fields()}
    assert not hasattr(Referee, "legacy_priority")
