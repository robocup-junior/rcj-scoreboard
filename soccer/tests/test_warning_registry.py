"""The warning registry, the two confirmation levels (M-C4b) and the shared confirm include."""

import datetime
import html
import pathlib

import pytest
from auditlog.models import LogEntry
from django.template.loader import render_to_string
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.todo import TodoContext, league_todo
from soccer import ripple
from soccer import schedule_problems as problems
from soccer import warnings as registry
from soccer.schedule_changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

pytestmark = pytest.mark.django_db
MIN = datetime.timedelta(minutes=1)


def _urls(stage, match):
    slug = stage.league.tournament.slug
    return (
        reverse("soccer:match_schedule", kwargs={"slug": slug, "code": match.code}),
        reverse(
            "soccer:stage_schedule",
            kwargs={"slug": slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        ),
        reverse(
            "soccer:stage_ripple",
            kwargs={"slug": slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        ),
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


def _form(match, field, hour, minute=0, **extra):
    return {
        "version": match.version,
        "scheduled_start": at(match.stage.league.tournament, hour, minute).strftime(
            "%Y-%m-%dT%H:%M"
        ),
        "field": field.pk,
        **extra,
    }


# --- The registry ----------------------------------------------------------------------


def test_every_kind_has_a_name_a_level_and_its_sentences():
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


def test_problem_detail_reads_the_registry(tournament, stage):
    slot_25(tournament)
    field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 9, 10), field=field, home_team=first.home_team)
    found = {p.kind: p.detail for p in problems.detect(tournament)}
    assert found[problems.FIELD_OVERLAP] == registry.detail(registry.FIELD_OVERLAP)
    assert found[problems.TEAM_OVERLAP] == registry.detail(registry.TEAM_OVERLAP)


def test_the_sentences_are_not_kept_by_hand_anywhere_else():
    """A sentence that lives in the registry is not retyped in a module or a template."""
    root = pathlib.Path(__file__).resolve().parents[2]
    needles = [
        "would be dangerously close",
        "is an unaligned slot",
        "is during a blocked period",
        "is already used by another match at this time",
        "already plays at this time",
        "that is not pinned",
        "not pinned would be moved",
    ]
    sources = [
        p
        for folder in ("soccer", "templates/soccer", "templates/stage")
        for p in (root / folder).rglob("*")
        if p.suffix in (".py", ".html")
        and "tests" not in p.parts
        and "migrations" not in p.parts
        and p.name != "warnings.py"
    ]
    for path in sources:
        text = path.read_text()
        for needle in needles:
            assert needle not in text, f"{needle!r} is hand-kept in {path}"


# --- Red: a team in two places at once is confirmed, not refused -------------------------


def test_a_team_in_two_places_asks_for_the_red_confirmation_and_logs_it(stage):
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


def test_an_amber_confirmation_never_saves_a_red_warning(host_client, stage):
    tournament, field, _first, second = _double_booking(stage)
    url, _stage_url, _ripple = _urls(stage, second)
    response = host_client.post(url, _form(second, field, 9, 10))
    assert response.status_code == 400
    assert response.context["schedule_needs_confirm"]
    assert response.context["schedule_level"] == registry.RED
    body = response.content.decode()
    assert "This needs a stronger confirmation" in body
    assert 'name="confirm_red"' in body and "a team is in two places at once" in body
    assert 'name="confirm_blocked"' not in body

    kinds = response.context["schedule_confirm_kinds"]
    amber = host_client.post(
        url, _form(second, field, 9, 10, confirm_blocked="1", confirm_kinds=kinds)
    )
    assert amber.status_code == 400
    bare = host_client.post(url, _form(second, field, 9, 10, confirm_red="1"))
    assert bare.status_code == 400  # a bare confirmation accepts nothing: no kinds posted
    second.refresh_from_db()
    assert second.scheduled_start is None

    red = host_client.post(url, _form(second, field, 9, 10, confirm_red="1", confirm_kinds=kinds))
    assert red.status_code == 302
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 10)


def test_red_and_amber_together_need_the_red_button_once(host_client, stage):
    tournament, field, first, second = _double_booking(stage)
    # 09:25 would be dangerously close for the team (amber) and, at 09:10, overlap (red).
    template = tournament.schedule_template
    template.rest_threshold_minutes = 25
    template.save(update_fields=["rest_threshold_minutes"])
    url, _s, _r = _urls(stage, second)
    response = host_client.post(url, _form(second, field, 9, 10))
    assert response.context["schedule_level"] == registry.RED
    kinds = response.context["schedule_confirm_kinds"]
    assert registry.TEAM_OVERLAP in kinds
    done = host_client.post(url, _form(second, field, 9, 10, confirm_red="1", confirm_kinds=kinds))
    assert done.status_code == 302
    assert first.pk


def test_the_same_field_at_the_same_time_stays_a_hard_stop(host_client, stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament)
    scheduled_match(stage, start=at(tournament, 9), field=field)
    other = pending_match(stage)
    url, _s, _r = _urls(stage, other)
    response = host_client.post(
        url,
        _form(
            other,
            field,
            9,
            10,
            confirm_red="1",
            confirm_blocked="1",
            confirm_kinds=[
                registry.FIELD_OVERLAP,
                registry.TEAM_OVERLAP,
            ],
        ),
    )
    assert response.status_code == 400
    assert not response.context["schedule_needs_confirm"]
    assert registry.sentence(registry.FIELD_OVERLAP) in response.content.decode()
    other.refresh_from_db()
    assert other.scheduled_start is None


def test_the_stage_board_shift_asks_for_red_then_saves(host_client, stage):
    tournament, field, first, second = _double_booking(stage)
    change_schedule(
        [ScheduleChange(second, second.version, at(tournament, 9, 50), field)],
    )
    second.refresh_from_db()
    _u, stage_url, _r = _urls(stage, second)
    post = {"matches": [second.pk], f"version_{second.pk}": second.version, "minutes": "-40"}
    response = host_client.post(stage_url, post)
    assert response.status_code == 400
    assert response.context["schedule_level"] == registry.RED
    assert 'name="confirm_red"' in response.content.decode()
    kinds = response.context["schedule_confirm_kinds"]
    done = host_client.post(stage_url, {**post, "confirm_red": "1", "confirm_kinds": kinds})
    assert done.status_code == 302
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 10)
    assert first.pk


def test_a_ripple_with_a_double_booking_applies_only_with_the_red_confirmation(host_client, stage):
    tournament, field, first, second = _double_booking(stage)
    change_schedule([ScheduleChange(second, second.version, at(tournament, 10), field)])
    second.refresh_from_db()
    _u, _s, ripple_url = _urls(stage, second)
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


def test_a_double_booked_team_is_a_to_do_until_it_is_resolved(stage):
    tournament, field, first, second = _double_booking(stage)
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
    assert item.title == f"{first.home_team.name} has two matches at the same time"
    assert not item.done and item.required and item.stage == stage
    assert first.code in item.hint and second.code in item.hint

    second.refresh_from_db()
    change_schedule([ScheduleChange(second, second.version, at(tournament, 11), field)])
    assert items() == []


# --- The include ---------------------------------------------------------------------------


def test_the_include_renders_amber_and_red_buttons_from_one_template():
    amber = render_to_string(
        "soccer/_warning_confirm.html",
        {"part": "buttons", "level": "amber", "kinds": ["team_rest"], "verb": "Place it"},
    )
    assert "Place it anyway" in amber and 'name="confirm_blocked"' in amber
    assert 'value="team_rest"' in amber and "btn-danger" not in amber
    red = render_to_string(
        "soccer/_warning_confirm.html",
        {"part": "buttons", "level": "red", "kinds": ["team_overlap"], "verb": "Place it"},
    )
    assert 'name="confirm_red"' in red and "btn-danger" in red
    assert f"Place it anyway{registry.RED_BUTTON_SUFFIX}" in red
    legend = render_to_string("soccer/_warning_confirm.html", {"part": "legend"})
    assert html.escape(registry.legend()) in legend


def test_a_confirmed_red_override_is_found_in_the_stored_schedule_scan(stage):
    tournament, field, _first, second = _double_booking(stage)
    change_schedule(
        [ScheduleChange(second, second.version, at(tournament, 9, 10), field)],
        confirmed_kinds={registry.TEAM_OVERLAP},
    )
    assert {p.kind for p in problems.detect(tournament)} == {problems.TEAM_OVERLAP}
    assert [(t, a.pk, b.pk) for t, a, b in problems.team_overlaps(tournament)] != []


def test_calendar_and_team_event_editors_use_the_shared_words():
    from pathlib import Path

    from soccer import calendar
    from soccer import warnings as registry

    assert calendar._PROBLEM_TEXT[registry.SOFT_BLOCK] == registry.name(registry.SOFT_BLOCK)
    assert calendar._PROBLEM_TEXT[registry.TEAM_EVENT_OVERLAP] == "Overlaps a team event"
    root = Path(__file__).resolve().parents[2] / "templates"
    for name in ("form.html", "series_form.html", "_warnings.html"):
        text = (root / "team_events" / name).read_text()
        assert "soccer/_warning_confirm.html" in text
    assert "anyway</button>" not in (root / "team_events" / "form.html").read_text()


def test_q3_what_was_refused_is_red_and_confirmable_except_the_same_table_clash():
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


def test_the_red_button_names_its_own_reason():
    assert "does not serve this league" in registry.button_suffix(
        registry.RED, [registry.WRONG_LEAGUE_TABLE]
    )
    assert registry.button_suffix(registry.RED, [registry.TEAM_OVERLAP]) == (
        ": a team is in two places at once"
    )
    assert "more than one" in registry.button_suffix(
        registry.RED, [registry.WRONG_LEAGUE_TABLE, registry.TEAM_OVERLAP]
    )
