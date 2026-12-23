"""#382 S2: min/max staffing, plan settings, pinned assignments, Importance column."""

import datetime
from decimal import Decimal

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.forms.schedule_template import ScheduleTemplateForm
from soccer.models import MatchReferee, RefereePlanSettings, SoccerStageConfig
from soccer.schedule.timing import referee_staffing_for
from soccer.tests.facets import facet
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
    make_soccer_stage,
)

pytestmark = pytest.mark.django_db


def _set(stage, **values):
    config = SoccerStageConfig.objects.get(stage=stage)
    for name, value in values.items():
        setattr(config, name, value)
    config.save()


def _payload(template, **extra):
    return {
        "default_match_duration_minutes": 40,
        "default_period_duration_minutes": 10,
        "default_half_time_duration_minutes": 5,
        "referees_per_match": template.referees_per_match,
        "conflict_rules_shown": "1",
        **extra,
    }


def facet_the_default_maximum_is_one_more_than_the_minimum(tournament, stage):
    assert referee_staffing_for(stage) == (1, 2)  # no soccer config at all


def facet_the_maximum_comes_from_the_stage_then_the_tournament_and_stops_at_5():
    stage, _ = make_soccer_stage()
    template = stage.league.tournament.schedule_template
    template.referees_per_match, template.referees_per_match_max = 2, 4
    template.save()
    assert referee_staffing_for(stage) == (2, 4)
    _set(stage, referees_per_match=3, referees_per_match_max=5)
    assert referee_staffing_for(stage) == (3, 5)
    template.referees_per_match = 5
    template.referees_per_match_max = None
    template.save()
    _set(stage, referees_per_match=None, referees_per_match_max=None)
    assert referee_staffing_for(stage) == (5, 5)


def facet_a_stage_minimum_above_the_tournament_maximum_lifts_the_maximum():
    stage, _ = make_soccer_stage()
    template = stage.league.tournament.schedule_template
    template.referees_per_match_max = 2
    template.save()
    _set(stage, referees_per_match=4)
    assert referee_staffing_for(stage) == (4, 4)


def facet_the_schedule_form_rejects_a_maximum_below_the_minimum_or_above_5(tournament):
    template = tournament.schedule_template
    form = ScheduleTemplateForm(
        _payload(template, referees_per_match=3, referees_per_match_max=2), instance=template
    )
    assert not form.is_valid()
    assert "referees_per_match_max" in form.errors
    form = ScheduleTemplateForm(_payload(template, referees_per_match_max=6), instance=template)
    assert not form.is_valid()
    form = ScheduleTemplateForm(_payload(template, referees_per_match_max=5), instance=template)
    assert form.is_valid(), form.errors
    form.save()
    template.refresh_from_db()
    assert template.referees_per_match_max == 5


def facet_a_stale_schedule_form_keeps_the_stored_maximum(tournament):
    template = tournament.schedule_template
    template.referees_per_match_max = 3
    template.save()
    payload = _payload(template)
    form = ScheduleTemplateForm(payload, instance=template)
    assert form.is_valid(), form.errors
    form.save()
    template.refresh_from_db()
    assert template.referees_per_match_max == 3


def facet_the_database_refuses_a_maximum_below_the_minimum_or_above_5(tournament):
    template = tournament.schedule_template
    for bad in (0, 6):
        with pytest.raises(IntegrityError), transaction.atomic():
            type(template).objects.filter(pk=template.pk).update(
                referees_per_match=1, referees_per_match_max=bad
            )
    template.referees_per_match = 3
    template.referees_per_match_max = 2
    with pytest.raises(ValidationError):
        template.full_clean()


def facet_the_stage_config_checks_its_maximum():
    stage, _ = make_soccer_stage()
    config = SoccerStageConfig.objects.get(stage=stage)
    config.referees_per_match, config.referees_per_match_max = 3, 2
    with pytest.raises(ValidationError) as caught:
        config.clean()
    assert "referees_per_match_max" in caught.value.message_dict
    with pytest.raises(IntegrityError), transaction.atomic():
        SoccerStageConfig.objects.filter(pk=config.pk).update(referees_per_match_max=6)


def facet_the_stage_form_saves_the_staffing_fields(host_client, tournament, league, stage):
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    config = SoccerStageConfigFactory(stage=stage)
    payload = {
        "name": stage.name,
        "stage_type": stage.stage_type,
        "rr_legs": config.rr_legs or 1,
        "referees_per_match": 2,
        "referees_per_match_max": 3,
    }
    assert host_client.post(url, payload).status_code == 302
    config.refresh_from_db()
    assert (config.referees_per_match, config.referees_per_match_max) == (2, 3)
    payload["referees_per_match_max"] = 1
    assert host_client.post(url, payload).status_code == 400  # max below min
    config.refresh_from_db()
    assert config.referees_per_match_max == 3
    del payload["referees_per_match"], payload["referees_per_match_max"]  # a stale tab
    assert host_client.post(url, payload).status_code == 302
    config.refresh_from_db()
    assert (config.referees_per_match, config.referees_per_match_max) == (2, 3)


def facet_plan_settings_are_created_lazily_with_the_defaults(tournament):
    assert not RefereePlanSettings.objects.filter(tournament=tournament).exists()
    settings = RefereePlanSettings.for_tournament(tournament)
    assert (settings.experienced_threshold, settings.very_experienced_threshold) == (
        Decimal("3.0"),
        Decimal("4.0"),
    )
    assert settings.time_limit_seconds == 10
    assert settings.w_coverage > 100 * max(
        settings.w_experienced, settings.w_composition, settings.w_workload
    )
    assert RefereePlanSettings.for_tournament(tournament).pk == settings.pk


def facet_plan_settings_are_audited_and_constrained(tournament):
    settings = RefereePlanSettings.for_tournament(tournament)
    settings.w_workload = 7
    settings.save()
    entry = LogEntry.objects.filter(
        content_type__model="refereeplansettings", object_pk=settings.pk
    ).latest("pk")
    assert "w_workload" in entry.changes
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereePlanSettings.objects.filter(pk=settings.pk).update(time_limit_seconds=21)
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereePlanSettings.objects.filter(pk=settings.pk).update(
            experienced_threshold=Decimal("4.5")
        )


@pytest.fixture
def match(stage):
    start = timezone.now().replace(second=0, microsecond=0) + datetime.timedelta(days=1)
    return MatchFactory(stage=stage, scheduled_start=start)


def _pin_url(match, mr):
    return reverse(
        "soccer:match_referee_pin",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number, "mr_pk": mr.pk},
    )


def facet_a_manual_assignment_is_pinned(host_client, match, tournament):
    referee = RefereeFactory(tournament=tournament)
    url = reverse(
        "soccer:match_referee_assign", kwargs={"slug": tournament.slug, "number": match.number}
    )
    host_client.post(url, {"referee": referee.pk, "role": "main"})
    assert MatchReferee.objects.get(match=match, referee=referee).pinned is True


def facet_pin_and_unpin_are_audited_and_visible(host_client, match, tournament):
    row = MatchRefereeFactory(match=match, referee=RefereeFactory(tournament=tournament))
    assert row.pinned is False
    assert host_client.post(_pin_url(match, row), {"pinned": "on"}).status_code == 302
    row.refresh_from_db()
    assert row.pinned is True
    entry = LogEntry.objects.filter(
        content_type__model="matchreferee", object_pk=row.pk, action=LogEntry.Action.UPDATE
    ).latest("pk")
    assert entry.changes["pinned"] == ["False", "True"]
    assert entry.actor is not None
    page = host_client.get(
        reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "number": match.number})
    )
    assert b"Pinned" in page.content
    assert host_client.post(_pin_url(match, row), {}).status_code == 302
    row.refresh_from_db()
    assert row.pinned is False


@pytest.mark.django_db
def test_scenarios(request, tournament):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, tournament) as get:  # the_default_maximum_is_one_more_than_the_minimum
        facet_the_default_maximum_is_one_more_than_the_minimum(
            tournament=tournament, stage=get("stage")
        )
    with facet(
        request, tournament
    ) as get:  # the_maximum_comes_from_the_stage_then_the_tournament_and_stops_at_5
        facet_the_maximum_comes_from_the_stage_then_the_tournament_and_stops_at_5()
    with facet(
        request, tournament
    ) as get:  # a_stage_minimum_above_the_tournament_maximum_lifts_the_maximum
        facet_a_stage_minimum_above_the_tournament_maximum_lifts_the_maximum()
    with facet(
        request, tournament
    ) as get:  # the_schedule_form_rejects_a_maximum_below_the_minimum_or_above_5
        facet_the_schedule_form_rejects_a_maximum_below_the_minimum_or_above_5(
            tournament=tournament
        )
    with facet(request, tournament) as get:  # a_stale_schedule_form_keeps_the_stored_maximum
        facet_a_stale_schedule_form_keeps_the_stored_maximum(tournament=tournament)
    with facet(
        request, tournament
    ) as get:  # the_database_refuses_a_maximum_below_the_minimum_or_above_5
        facet_the_database_refuses_a_maximum_below_the_minimum_or_above_5(tournament=tournament)
    with facet(request, tournament) as get:  # the_stage_config_checks_its_maximum
        facet_the_stage_config_checks_its_maximum()
    with facet(request, tournament) as get:  # the_stage_form_saves_the_staffing_fields
        facet_the_stage_form_saves_the_staffing_fields(
            host_client=get("host_client"),
            tournament=tournament,
            league=get("league"),
            stage=get("stage"),
        )
    with facet(request, tournament) as get:  # plan_settings_are_created_lazily_with_the_defaults
        facet_plan_settings_are_created_lazily_with_the_defaults(tournament=tournament)
    with facet(request, tournament) as get:  # plan_settings_are_audited_and_constrained
        facet_plan_settings_are_audited_and_constrained(tournament=tournament)
    with facet(request, tournament) as get:  # a_manual_assignment_is_pinned
        facet_a_manual_assignment_is_pinned(
            host_client=get("host_client"), match=get("match"), tournament=tournament
        )
    with facet(request, tournament) as get:  # pin_and_unpin_are_audited_and_visible
        facet_pin_and_unpin_are_audited_and_visible(
            host_client=get("host_client"), match=get("match"), tournament=tournament
        )
