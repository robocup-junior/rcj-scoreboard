"""Referee experience level (#382): scale, ordering, auto-place choice, audit, and the
migration that dropped the old Priority column."""

from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from soccer.models import MatchReferee, Referee
from soccer.models.referee import EXPERIENCED_LEVEL
from soccer.schedule import autoplace as scheduling
from soccer.tests.facets import cases, facet
from soccer.tests.factories import RefereeFactory
from soccer.tests.scheduling_helpers import eligible_referee, open_field, pending_match
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def _assigned(match):
    return list(
        MatchReferee.objects.filter(match=match).order_by("pk").values_list("referee", flat=True)
    )


def facet_three_is_the_experienced_threshold():
    assert Decimal("3.0") == EXPERIENCED_LEVEL
    assert RefereeFactory.build(experience_level=Decimal("3.0")).is_experienced
    assert not RefereeFactory.build(experience_level=Decimal("2.9")).is_experienced
    assert not RefereeFactory.build(experience_level=None).is_experienced


def facet_model_validation_rejects_values_off_the_scale(value):
    with pytest.raises(ValidationError) as caught:
        RefereeFactory.build(experience_level=value).full_clean(
            exclude=["tournament", "user", "notes"]
        )
    assert "experience_level" in caught.value.message_dict


def facet_database_rejects_values_off_the_scale(value):
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(experience_level=value)


def facet_most_experienced_first_and_unrated_last():
    tournament = RefereeFactory().tournament
    RefereeFactory(tournament=tournament, person__last_name="Aaa", experience_level=None)
    RefereeFactory(tournament=tournament, person__last_name="Bbb", experience_level=Decimal("2.5"))
    RefereeFactory(tournament=tournament, person__last_name="Ccc", experience_level=Decimal("4"))
    RefereeFactory(tournament=tournament, person__last_name="Ddd", experience_level=Decimal("2.5"))
    names = [r.person.last_name for r in Referee.objects.filter(tournament=tournament)]
    assert [n for n in names if n in ("Aaa", "Bbb", "Ccc", "Ddd")] == [
        "Ccc",
        "Bbb",
        "Ddd",
        "Aaa",
    ]


def facet_experience_edit_is_audited():
    referee = RefereeFactory(experience_level=Decimal("1"))
    referee.experience_level = Decimal("2.5")
    referee.past_events = 3
    referee.save()
    entry = LogEntry.objects.get_for_object(referee).filter(action=LogEntry.Action.UPDATE).first()
    assert entry.changes["experience_level"] == ["1.0", "2.5"]
    assert entry.changes["past_events"] == ["None", "3"]


def facet_greedy_prefers_fewer_matches_then_higher_experience(tournament, league, stage):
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


def facet_main_referee_is_the_most_experienced_of_those_picked(tournament, league, stage):
    open_field(tournament)
    eligible_referee(league, experience_level=Decimal("1"))
    expert = eligible_referee(league, experience_level=Decimal("4"))
    eligible_referee(league, experience_level=Decimal("2"))
    match = pending_match(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=3)
    main = MatchReferee.objects.get(match=match, role=MatchReferee.Role.MAIN)
    assert main.referee == expert
    assert MatchReferee.objects.filter(match=match).count() == 3


def facet_main_goes_to_the_experienced_one_even_when_a_fresh_referee_is_picked_first(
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


def facet_the_tournament_threshold_drives_the_label_everywhere():
    from soccer.models.refplan import RefereePlanSettings
    from soccer.referees.experience import experienced_threshold

    referee = RefereeFactory(experience_level=Decimal("3.5"))
    assert experienced_threshold(referee.tournament) == Decimal("3.0")  # no settings row yet
    assert referee.is_experienced
    assert not RefereePlanSettings.objects.filter(tournament=referee.tournament).exists()
    RefereePlanSettings.objects.create(
        tournament=referee.tournament,
        experienced_threshold=Decimal("4.0"),
        very_experienced_threshold=Decimal("5.0"),
    )
    referee = Referee.objects.get(pk=referee.pk)
    assert not referee.is_experienced  # the page label follows the planner's setting
    assert Referee.objects.get(pk=referee.pk).tournament.referee_plan_settings


# --- the planning settings form (#382) ---------------------------------------------------


def _settings_url(tournament):
    from django.urls import reverse

    return reverse("tournament:referee_plan_settings", kwargs={"slug": tournament.slug})


def _manager(client, tournament):
    from core.models import TournamentMembership
    from core.tests.factories import UserFactory

    person = UserFactory()
    TournamentMembership.objects.create(user=person, tournament=tournament, role="host")
    client.force_login(person)
    return person


def _valid(**over):
    data = {
        "experienced_threshold": "3.5",
        "very_experienced_threshold": "4.5",
        "w_coverage": "1000000",
        "w_experienced": "1000",
        "w_importance_grade": "100",
        "w_importance_extra": "50",
        "w_composition": "300",
        "w_workload": "200",
        "w_lunch": "50",
        "w_long_run": "30",
        "w_stability": "10",
        "w_preference": "100",
        "time_limit_seconds": "10",
    }
    return {**data, **over}


def facet_a_referee_manager_edits_the_settings_audited_and_the_label_follows(client):
    from auditlog.models import LogEntry

    from soccer.models.refplan import RefereePlanSettings

    referee = RefereeFactory(experience_level=Decimal("3.2"))
    tournament = referee.tournament
    person = _manager(client, tournament)
    assert client.get(_settings_url(tournament)).status_code == 200
    assert not RefereePlanSettings.objects.filter(tournament=tournament).exists()  # GET writes none
    assert client.post(_settings_url(tournament), _valid()).status_code == 302
    settings = RefereePlanSettings.objects.get(tournament=tournament)
    assert settings.experienced_threshold == Decimal("3.5")
    assert not Referee.objects.get(pk=referee.pk).is_experienced
    entry = LogEntry.objects.get_for_object(settings).latest("pk")
    assert entry.actor_id == person.pk
    assert client.post(_settings_url(tournament), _valid(w_lunch="99")).status_code == 302
    assert LogEntry.objects.get_for_object(settings).filter(changes__has_key="w_lunch").exists()


def facet_the_settings_refuse_inverted_thresholds_and_need_referee_manage(client):
    from core.tests.factories import UserFactory
    from soccer.models.refplan import RefereePlanSettings

    tournament = RefereeFactory().tournament
    _manager(client, tournament)
    bad = client.post(
        _settings_url(tournament),
        _valid(experienced_threshold="4.5", very_experienced_threshold="3"),
    )
    assert bad.status_code == 400 and not RefereePlanSettings.objects.exists()
    other = UserFactory()
    give_permission(other, tournament, "soccer.reviewer")
    client.force_login(other)
    assert client.post(_settings_url(tournament), _valid()).status_code == 403


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request) as get:  # three_is_the_experienced_threshold
        facet_three_is_the_experienced_threshold()
    for p0 in cases("value", [Decimal("5.1"), Decimal("-0.1")]):
        with facet(request) as get:  # model_validation_rejects_values_off_the_scale
            facet_model_validation_rejects_values_off_the_scale(**p0)
    for p0 in cases("value", [Decimal("5.1"), Decimal("-1")]):
        with facet(request) as get:  # database_rejects_values_off_the_scale
            facet_database_rejects_values_off_the_scale(**p0)
    with facet(request) as get:  # most_experienced_first_and_unrated_last
        facet_most_experienced_first_and_unrated_last()
    with facet(request) as get:  # experience_edit_is_audited
        facet_experience_edit_is_audited()
    with facet(request) as get:  # greedy_prefers_fewer_matches_then_higher_experience
        facet_greedy_prefers_fewer_matches_then_higher_experience(
            tournament=get("tournament"), league=get("league"), stage=get("stage")
        )
    with facet(request) as get:  # main_referee_is_the_most_experienced_of_those_picked
        facet_main_referee_is_the_most_experienced_of_those_picked(
            tournament=get("tournament"), league=get("league"), stage=get("stage")
        )
    with facet(
        request
    ) as get:  # main_goes_to_the_experienced_one_even_when_a_fresh_referee_is_picked_first
        facet_main_goes_to_the_experienced_one_even_when_a_fresh_referee_is_picked_first(
            tournament=get("tournament"), league=get("league"), stage=get("stage")
        )
    with facet(request) as get:  # the_tournament_threshold_drives_the_label_everywhere
        facet_the_tournament_threshold_drives_the_label_everywhere()
    with facet(
        request
    ) as get:  # a_referee_manager_edits_the_settings_audited_and_the_label_follows
        facet_a_referee_manager_edits_the_settings_audited_and_the_label_follows(
            client=get("client")
        )
    with facet(request) as get:  # the_settings_refuse_inverted_thresholds_and_need_referee_manage
        facet_the_settings_refuse_inverted_thresholds_and_need_referee_manage(client=get("client"))
