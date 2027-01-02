"""The warning registry, the two confirmation levels (M-C4b) and the shared confirm include."""

import datetime
import html

import pytest
from auditlog.models import LogEntry
from django.template.loader import render_to_string
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from soccer.schedule import problems, ripple
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.tests.calendar_moves_helpers import api, post, run_variants
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

pytestmark = pytest.mark.django_db
MIN = datetime.timedelta(minutes=1)


def _ripple_url(stage):
    return reverse(
        "soccer:stage_ripple",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _double_booking(stage):
    """A team's 09:00 match on one field, and a second match of the same team to place."""
    tournament = stage.league.tournament
    slot_25(tournament)
    tournament.schedule_template.rest_threshold_minutes = 25  # one slot, as these tests count
    tournament.schedule_template.save(update_fields=["rest_threshold_minutes"])
    first_field = open_field(tournament)
    second_field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=first_field)
    second = pending_match(stage, home_team=first.home_team)
    return tournament, second_field, first, second


# --- The registry ----------------------------------------------------------------------


def _every_kind_has_a_name_a_level_and_its_sentences():
    for key, kind in registry.REGISTRY.items():
        assert kind.key == key and kind.name and kind.level in (registry.AMBER, registry.RED)
        assert kind.sentence
    assert registry.REGISTRY[registry.TEAM_OVERLAP].level == registry.RED
    assert registry.REGISTRY[registry.TEAM_REST].level == registry.AMBER
    # Hard conflicts are listed red; only the physically impossible one stays refused for good.
    assert registry.REGISTRY[registry.FIELD_OVERLAP].level == registry.RED
    assert registry.get(registry.FIELD_OVERLAP).refused
    assert registry.TEAM_OVERLAP in registry.RED_CONFIRMABLE_KINDS
    assert registry.FIELD_OVERLAP not in registry.CONFIRMABLE_KINDS
    assert registry.level_of([registry.TEAM_REST, registry.TEAM_OVERLAP]) == registry.RED
    assert registry.level_of([registry.TEAM_REST]) == registry.AMBER
    assert registry.level_of([]) is None


# --- Red: a team in two places at once is confirmed, not refused -------------------------


def _a_team_in_two_places_asks_for_the_red_confirmation_and_logs_it(stage):
    tournament, field, _first, second = _double_booking(stage)
    change = ScheduleChange(second, second.version, at(tournament, 9, 10), field)
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change])
    exc = caught.value
    assert exc.needs_confirm and exc.level == registry.RED
    assert exc.confirm_kinds == {registry.TEAM_OVERLAP}
    assert "already plays at this time" in exc.errors[0]
    second.refresh_from_db()
    assert second.scheduled_start is None

    change_schedule([change], confirmed_kinds={registry.TEAM_OVERLAP})

    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 10)
    entry = LogEntry.objects.filter(object_pk=str(second.pk)).latest("timestamp")
    assert "confirmed_team_overlap" in entry.changes


def _red_and_amber_together_need_the_red_confirmation_once(host_client, stage):
    tournament, field, _first, second = _double_booking(stage)
    # 09:10 is off the league's grid (amber) and the team already plays then (red).
    url = api("calendar_move", tournament)
    payload = {
        "match": second.pk,
        "version": second.version,
        "start": f"{tournament.start_date.isoformat()}T09:10",
        "table": field.pk,
    }
    asked = post(host_client, url, payload).json()
    assert asked["needs_confirm"] and asked["strong"] and asked["kinds"]
    assert registry.TEAM_OVERLAP in {key.split(":", 1)[1] for key in asked["accepted"]}
    payload["confirm"] = {"kinds": asked["kinds"], "accepted": asked["accepted"]}
    assert post(host_client, url, payload).status_code == 200
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 10)


def _a_ripple_with_a_double_booking_applies_only_with_the_red_confirmation(host_client, stage):
    tournament, field, first, second = _double_booking(stage)
    change_schedule([ScheduleChange(second, second.version, at(tournament, 10), field)])
    second.refresh_from_db()
    ripple_url = _ripple_url(stage)
    result = ripple.preview(stage, {second.pk: second.version}, -50)
    assert result.level == registry.RED and result.token

    page = host_client.post(
        ripple_url, {"matches": [second.pk], f"version_{second.pk}": second.version, "minutes": -50}
    )
    body = page.content.decode()
    assert page.context["ripple_level"] == registry.RED
    assert "This needs a stronger confirmation" in body and 'name="confirm_red"' in body

    refused = host_client.post(ripple_url, {"action": "apply", "token": result.token})
    assert refused.status_code == 302
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 10)

    applied = host_client.post(
        ripple_url, {"action": "apply", "token": result.token, "confirm_red": "1"}
    )
    assert applied.status_code == 302
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 10)
    assert first.pk


# --- The to-do item ------------------------------------------------------------------------


def _a_double_booked_team_is_a_to_do_until_it_is_resolved(stage):
    tournament, field, _first, second = _double_booking(stage)
    host = StaffSnapshot(everything=True)

    def items():
        ctx = TodoContext.load(tournament, staff=host, leagues=[stage.league])
        return [i for i in league_todo(stage.league, ctx=ctx) if i.step == "team_overlap"]

    assert items() == []
    change_schedule(
        [ScheduleChange(second, second.version, at(tournament, 9, 10), field)],
        confirmed_kinds={registry.TEAM_OVERLAP},
    )
    (item,) = items()
    where = f"{stage.league.abbrev} {stage.name}"
    assert item.title == f"Resolve 1 match of {where} that puts a team in two places at once"
    assert not item.done and item.required and item.stage == stage
    assert item.notice.text == f"1 match puts a team in two places at once: {where}."

    second.refresh_from_db()
    change_schedule([ScheduleChange(second, second.version, at(tournament, 11), field)])
    assert items() == []


# --- The include ---------------------------------------------------------------------------


def _the_include_renders_amber_and_red_buttons_from_one_template():
    amber = render_to_string(
        "soccer/_warning_confirm.html",
        {
            "part": "buttons",
            "level": "amber",
            "kinds": ["team_rest"],
            "label": "Schedule it anyway",
        },
    )
    assert "Schedule it anyway" in amber and 'name="confirm_blocked"' in amber
    assert 'value="team_rest"' in amber and "btn-danger" not in amber
    red = render_to_string(
        "soccer/_warning_confirm.html",
        {
            "part": "buttons",
            "level": "red",
            "kinds": ["team_overlap"],
            "label": "Schedule it anyway",
        },
    )
    assert 'name="confirm_red"' in red and "btn-danger" in red
    assert f"Schedule it anyway{registry.RED_BUTTON_SUFFIX}" in red
    legend = render_to_string("soccer/_warning_confirm.html", {"part": "legend"})
    assert html.escape(registry.legend()) in legend


def _a_confirmed_red_override_is_found_in_the_stored_schedule_scan(stage):
    tournament, field, _first, second = _double_booking(stage)
    change_schedule(
        [ScheduleChange(second, second.version, at(tournament, 9, 10), field)],
        confirmed_kinds={registry.TEAM_OVERLAP},
    )
    assert {p.kind for p in problems.detect(tournament)} == {problems.TEAM_OVERLAP}
    assert [p.kind for p in problems.team_clashes(tournament)] == [problems.TEAM_OVERLAP]


def _q3_what_was_refused_is_red_and_confirmable_except_the_same_table_clash():
    for key in (
        registry.WRONG_LEAGUE_TABLE,
        registry.OUTSIDE_TOURNAMENT_DATES,
        registry.REFEREE_CONFLICT,
        registry.REFEREE_OVERLAP,
        registry.OUTSIDE_WINDOW,
    ):
        assert registry.get(key).level == registry.RED and not registry.get(key).refused
        assert key in registry.RED_CONFIRMABLE_KINDS
    assert registry.get(registry.FIELD_OVERLAP).refused  # two matches, one table: a swap


def _the_red_button_names_its_own_reason():
    assert "does not serve this league" in registry.button_suffix(
        registry.RED, [registry.WRONG_LEAGUE_TABLE]
    )
    assert registry.button_suffix(registry.RED, [registry.TEAM_OVERLAP]) == (
        ": a team is in two places at once"
    )
    assert "more than one" in registry.button_suffix(
        registry.RED, [registry.WRONG_LEAGUE_TABLE, registry.TEAM_OVERLAP]
    )


def test_warning_registry(stage, host_client, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _every_kind_has_a_name_a_level_and_its_sentences,
            _a_team_in_two_places_asks_for_the_red_confirmation_and_logs_it,
            _red_and_amber_together_need_the_red_confirmation_once,
            _a_ripple_with_a_double_booking_applies_only_with_the_red_confirmation,
            _a_double_booked_team_is_a_to_do_until_it_is_resolved,
            _the_include_renders_amber_and_red_buttons_from_one_template,
            _a_confirmed_red_override_is_found_in_the_stored_schedule_scan,
            _q3_what_was_refused_is_red_and_confirmable_except_the_same_table_clash,
            _the_red_button_names_its_own_reason,
        ],
        stage=stage,
        host_client=host_client,
        host=host,
    )
