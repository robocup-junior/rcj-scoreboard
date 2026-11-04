"""The setup wizard (#310 W2): shell, overview and the leagues step."""

import datetime

import pytest
from django.urls import reverse

from core import setup_templates
from core.models import League, NotificationSettings
from core.setup_apply import apply_template
from core.tests.factories import LeagueFactory
from soccer.models import LeagueScheduleOverrides
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, tournament):
    return reverse(
        f"tournament:setup_{name}" if name else "tournament:setup", kwargs={"slug": tournament.slug}
    )


@pytest.fixture
def templated(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    return tournament


def test_access(client_for, tournament):
    for name in ("", "leagues", "days", "venue", "plans", "people", "review"):
        url = _url(name, tournament)
        assert_access(client_for, url, anon=404, viewer=403, scorer=403, host=200, region_admin=200)
    assert_access(
        client_for, _url("leagues", tournament), method="post", anon=404, viewer=403, scorer=403
    )


def test_overview_points_at_the_first_open_step(host_client, templated):
    response = host_client.get(_url("", templated))
    assert response.context["resume"]["step"].key == "leagues"
    assert b"RoboCupJunior standard" in response.content
    LeagueFactory(tournament=templated)
    assert host_client.get(_url("", templated)).context["resume"]["step"].key == "venue"


def test_the_leagues_step_preticks_the_templates_selectable_leagues(host_client, templated):
    form = host_client.get(_url("leagues", templated)).context["form"]
    assert form.initial["leagues"] == [
        "soccer_entry_infrared",
        "soccer_entry_standard_kit",
        "soccer_infrared",
        "soccer_vision",
    ]
    assert form.initial["slot_minutes"] == 40


def test_the_leagues_step_offers_rescue_unticked_and_creates_it_when_ticked(host_client, templated):
    response = host_client.get(_url("leagues", templated))
    rows = {row["entry"].abbrev: row for row in response.context["form"].rows}
    assert not rows["RL"]["checked"] and not rows["RSIM"]["checked"]
    assert "ONSTAGE" not in rows
    assert b"Rescue Line (RL)" in response.content
    response = _post(host_client, templated, ["rescue_maze_entry"])
    assert response.status_code == 302
    league = templated.leagues.get()
    assert (league.abbrev, league.league_type) == ("RME", "rescue")
    assert league.rescue_config.subleague == "maze_entry"
    assert league.stages.count() == 2


def test_without_a_template_nothing_is_preticked(host_client, tournament):
    form = host_client.get(_url("leagues", tournament)).context["form"]
    assert form.initial["leagues"] == []


def _post(client, tournament, leagues, **extra):
    data = {"leagues": leagues, "slot_minutes": 40, "grid_start": "", **extra}
    return client.post(_url("leagues", tournament), data)


def test_saving_creates_the_leagues_with_their_profiles_and_sets_the_defaults(
    host_client, templated
):
    response = _post(
        host_client,
        templated,
        ["soccer_infrared", "soccer_entry_standard_kit"],
        slot_minutes=45,
        grid_start="10:00",
    )
    assert response.status_code == 302
    assert response["Location"] == _url("days", templated)
    infrared = templated.leagues.get(catalog_key="soccer_infrared")
    assert (infrared.abbrev, infrared.table_type, infrared.inspection_profile.category) == (
        "SIR",
        "2v2",
        "infrared",
    )
    assert templated.leagues.get(catalog_key="soccer_entry_standard_kit").table_type == "1v1"
    schedule = templated.schedule_template
    schedule.refresh_from_db()
    assert schedule.default_match_duration == datetime.timedelta(minutes=45)
    assert schedule.grid_anchor == datetime.time(10)


def test_saving_twice_makes_no_duplicates(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    response = _post(host_client, templated, ["soccer_vision"])
    assert response.status_code == 302
    assert templated.leagues.count() == 1


def test_unticking_an_unused_league_asks_first_and_removes_it_on_confirm(host_client, templated):
    _post(host_client, templated, ["soccer_vision", "soccer_infrared"])
    response = _post(host_client, templated, ["soccer_infrared"])
    assert response.status_code == 200  # the confirmation page, nothing deleted yet
    assert [lg.abbrev for lg in response.context["confirm_removal"]] == ["SV"]
    assert b"Leave out 1 league?" in response.content
    assert b"Leave out and save" in response.content
    assert b"nothing is lost" in response.content
    assert b"Remove" not in response.content  # no destructive wording for an unused league
    assert templated.leagues.count() == 2
    confirmed = _post(host_client, templated, ["soccer_infrared"], confirm_remove="1")
    assert confirmed.status_code == 302
    assert list(templated.leagues.values_list("abbrev", flat=True)) == ["SIR"]


def test_a_league_with_data_is_locked_and_links_to_its_delete_page(host_client, templated):
    from core.tests.factories import TeamFactory

    _post(host_client, templated, ["soccer_vision", "soccer_infrared"])
    sv = templated.leagues.get(abbrev="SV")
    TeamFactory.create_batch(2, league=sv)
    page = host_client.get(_url("leagues", templated))
    row = next(r for r in page.context["form"].rows if r["entry"].abbrev == "SV")
    assert row["locked"] == "In use: 2 teams." and row["checked"]
    delete = reverse("tournament:league_delete", kwargs={"slug": templated.slug, "abbrev": "SV"})
    assert delete.encode() in page.content
    # A disabled box is never posted; the league survives its absence, with no confirmation.
    response = _post(host_client, templated, ["soccer_infrared"])
    assert response.status_code == 302
    assert templated.leagues.filter(abbrev="SV").exists()


def test_a_soccer_league_with_the_stages_the_wizard_made_is_left_out_with_them(
    host_client, templated
):
    from core.models import Stage

    _post(host_client, templated, ["soccer_vision", "soccer_infrared"])
    sv = templated.leagues.get(abbrev="SV")
    host_client.post(_url("plans", templated), {f"use_{sv.pk}": "on", f"rounds_{sv.pk}": 3})
    assert sv.stages.count() == 2
    page = host_client.get(_url("leagues", templated))
    row = next(r for r in page.context["form"].rows if r["entry"].abbrev == "SV")
    assert row["locked"] == "" and row["checked"]  # empty stages do not lock it
    response = _post(host_client, templated, ["soccer_infrared"])
    assert response.status_code == 200
    assert b"Their empty stages go with it" in response.content
    confirmed = _post(host_client, templated, ["soccer_infrared"], confirm_remove="1")
    assert confirmed.status_code == 302
    assert list(templated.leagues.values_list("abbrev", flat=True)) == ["SIR"]
    assert not Stage.objects.filter(league_id=sv.pk).exists()


def test_a_soccer_league_whose_stage_has_entries_is_locked(host_client, templated):
    from core.tests.factories import StageEntryFactory

    _post(host_client, templated, ["soccer_vision"])
    sv = templated.leagues.get()
    host_client.post(_url("plans", templated), {f"use_{sv.pk}": "on", f"rounds_{sv.pk}": 3})
    StageEntryFactory(stage=sv.stages.get(name="Swiss"))
    page = host_client.get(_url("leagues", templated))
    row = next(r for r in page.context["form"].rows if r["entry"].abbrev == "SV")
    assert "1 stage entry" in row["locked"]


def test_a_catalog_made_rescue_league_is_left_out_with_its_stages(host_client, templated):
    from core.models import Stage

    _post(host_client, templated, ["rescue_line", "soccer_infrared"])
    rl = templated.leagues.get(abbrev="RL")
    assert rl.stages.count() == 2
    page = host_client.get(_url("leagues", templated))
    row = next(r for r in page.context["form"].rows if r["entry"].abbrev == "RL")
    assert row["locked"] == "" and row["checked"]
    assert _post(host_client, templated, ["soccer_infrared"]).status_code == 200
    assert templated.leagues.count() == 2
    confirmed = _post(host_client, templated, ["soccer_infrared"], confirm_remove="1")
    assert confirmed.status_code == 302
    assert list(templated.leagues.values_list("abbrev", flat=True)) == ["SIR"]
    assert not Stage.objects.filter(league_id=rl.pk).exists()


def test_a_league_used_since_the_page_loaded_is_kept_on_confirm(host_client, templated):
    from core.tests.factories import TeamFactory

    _post(host_client, templated, ["soccer_vision"])
    TeamFactory(league=templated.leagues.get())  # added in another tab after the page loaded
    # A stale form: the box looks unticked, the league has meanwhile become locked, so it stays.
    response = _post(host_client, templated, [], confirm_remove="1")
    assert response.status_code == 302
    assert templated.leagues.filter(abbrev="SV").exists()


def test_unticking_nothing_never_asks(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    assert _post(host_client, templated, ["soccer_vision"]).status_code == 302


def test_removing_only_the_unticked_and_adding_in_one_save(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    _post(host_client, templated, ["soccer_infrared"], confirm_remove="1")
    assert list(templated.leagues.values_list("abbrev", flat=True)) == ["SIR"]


def test_a_taken_code_is_refused_and_creates_nothing(host_client, templated):
    LeagueFactory(tournament=templated, abbrev="SIR", name="Mine")
    response = _post(host_client, templated, ["soccer_infrared", "soccer_vision"])
    assert response.status_code == 400
    assert "SIR" in str(response.context["form"].errors["leagues"])
    assert templated.leagues.count() == 1


def test_a_leagues_own_values_survive_unless_its_box_is_ticked(host_client, templated):
    _post(host_client, templated, ["soccer_vision"])
    league = templated.leagues.get()
    LeagueScheduleOverrides.objects.create(
        league=league, match_duration=datetime.timedelta(minutes=30), grid_anchor=datetime.time(11)
    )
    page = host_client.get(_url("leagues", templated))
    assert "SV: slot 30 min, grid start 11:00" in [
        c[1] for c in page.context["form"].fields["use_shared"].choices
    ]
    _post(host_client, templated, ["soccer_vision"], slot_minutes=50)
    assert LeagueScheduleOverrides.objects.filter(league=league).exists()
    _post(host_client, templated, ["soccer_vision"], slot_minutes=50, use_shared=[str(league.pk)])
    assert not LeagueScheduleOverrides.objects.filter(league=league).exists()


@pytest.mark.parametrize(
    "bad", [{"slot_minutes": 0}, {"slot_minutes": "x"}, {"grid_start": "25:00"}]
)
def test_bad_values_re_render_without_saving(host_client, templated, bad):
    response = _post(host_client, templated, ["soccer_vision"], **bad)
    assert response.status_code == 400
    assert not templated.leagues.exists()


def test_an_archived_tournament_refuses_the_save(host_client, templated):
    templated.is_archived = True
    templated.save()
    assert _post(host_client, templated, ["soccer_vision"]).status_code == 423
    assert not League.objects.filter(tournament=templated).exists()
    assert host_client.get(_url("", templated)).status_code == 200


def test_creating_from_a_template_lands_in_the_wizard(client, region_admin, tournament):
    client.force_login(region_admin)
    payload = {
        "name": "Wizard Cup",
        "slug": "wizard-cup",
        "region": tournament.region,
        "start_date": "2026-06-01",
        "end_date": "2026-06-03",
        "timezone": "Europe/Bratislava",
        "description": "",
        "start_from": "rcj-standard",
    }
    response = client.post(reverse("core:tournament_create"), payload)
    assert response["Location"] == "/t/wizard-cup/setup/leagues/"
    # Nothing: today's behaviour, the dashboard.
    payload.update(slug="plain-cup", start_from="")
    assert client.post(reverse("core:tournament_create"), payload)["Location"] == "/t/plain-cup/"


# --- the event days step ---------------------------------------------------------


def _days_post(client, tournament, blocks, **extra):
    data = {"day_starts_at": "09:00", "day_ends_at": "18:00", "blocks": blocks, **extra}
    return client.post(_url("days", tournament), data)


@pytest.fixture
def three_days(templated):
    templated.start_date = datetime.date(2026, 7, 1)  # a Wednesday
    templated.end_date = datetime.date(2026, 7, 3)
    templated.save()
    return templated


def test_the_days_step_lists_the_days_and_the_templates_blocks(host_client, three_days):
    response = host_client.get(_url("days", three_days))
    days = response.context["days"]
    assert [d["date"] for d in days] == [datetime.date(2026, 7, n) for n in (1, 2, 3)]
    assert [[p.spec.name for p in d["planned"]] for d in days] == [
        ["Opening ceremony", "Lunch"],
        ["Lunch"],
        ["Lunch", "Awards ceremony"],
    ]
    assert b"Wednesday 01 Jul 2026" in response.content
    form = response.context["form"]
    assert len(form.initial["blocks"]) == 5
    assert form.initial["day_starts_at"] == datetime.time(9)


def test_the_opening_ceremony_is_planned_an_hour_after_the_day_starts(host_client, three_days):
    three_days.day_starts_at = datetime.time(8, 30)
    three_days.save()
    days = host_client.get(_url("days", three_days)).context["days"]
    ceremony = days[0]["planned"][0]
    assert ceremony.spec.name == "Opening ceremony"
    assert (ceremony.start, ceremony.end) == (datetime.time(9, 30), datetime.time(10, 15))


def test_saving_places_the_blocks_on_the_right_days(host_client, three_days):
    form = host_client.get(_url("days", three_days)).context["form"]
    response = _days_post(host_client, three_days, form.initial["blocks"])
    assert response.status_code == 302
    import zoneinfo

    tz = zoneinfo.ZoneInfo(three_days.timezone)
    blocks = [
        (
            e.name,
            e.starts_at.astimezone(tz).date(),
            e.starts_at.astimezone(tz).time(),
            e.ends_at.astimezone(tz).time(),
            e.kind,
            e.grid_after,
            e.leagues.first(),
        )
        for e in three_days.team_events.order_by("starts_at")
    ]
    assert blocks == [
        (
            "Opening ceremony",
            datetime.date(2026, 7, 1),
            datetime.time(10),
            datetime.time(10, 45),
            "blocked",
            "restart",
            None,
        ),
        (
            "Lunch",
            datetime.date(2026, 7, 1),
            datetime.time(12),
            datetime.time(13),
            "lunch",
            "",
            None,
        ),
        (
            "Lunch",
            datetime.date(2026, 7, 2),
            datetime.time(12),
            datetime.time(13),
            "lunch",
            "",
            None,
        ),
        (
            "Lunch",
            datetime.date(2026, 7, 3),
            datetime.time(12),
            datetime.time(13),
            "lunch",
            "",
            None,
        ),
        (
            "Awards ceremony",
            datetime.date(2026, 7, 3),
            datetime.time(15, 30),
            datetime.time(16, 30),
            "blocked",
            "keep",
            None,
        ),
    ]


def test_saving_twice_adds_nothing_and_a_hand_made_lunch_counts(host_client, three_days):
    from core.tests.factories import make_event_block

    make_event_block(
        tournament=three_days,
        name="Meal",
        date=datetime.date(2026, 7, 2),
        starts_at=datetime.time(12, 30),
        ends_at=datetime.time(13, 30),
        kind="lunch",
    )
    form = host_client.get(_url("days", three_days)).context["form"]
    assert len(form.initial["blocks"]) == 4  # the 2 July lunch is already there
    _days_post(host_client, three_days, form.initial["blocks"])
    count = three_days.team_events.count()
    again = host_client.get(_url("days", three_days)).context["form"]
    assert again.initial["blocks"] == []
    _days_post(host_client, three_days, [])
    assert three_days.team_events.count() == count == 5


def test_unticked_blocks_are_not_created_and_hours_save_alone(host_client, three_days):
    response = _days_post(host_client, three_days, [], day_starts_at="08:30", day_ends_at="17:00")
    assert response.status_code == 302
    three_days.refresh_from_db()
    assert (three_days.day_starts_at, three_days.day_ends_at) == (
        datetime.time(8, 30),
        datetime.time(17),
    )
    assert not three_days.team_events.exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"day_ends_at": ""},
        {"day_starts_at": "18:00", "day_ends_at": "09:00"},
        {"blocks": ["x|2026-07-01|09:00"]},
    ],
)
def test_bad_days_re_render_without_saving(host_client, three_days, bad):
    response = (
        _days_post(host_client, three_days, [], **bad)
        if "blocks" not in bad
        else host_client.post(
            _url("days", three_days), {"day_starts_at": "09:00", "day_ends_at": "18:00", **bad}
        )
    )
    assert response.status_code == 400
    assert not three_days.team_events.exists()


def test_a_tournament_without_a_template_has_no_blocks_to_add(host_client, tournament):
    response = host_client.get(_url("days", tournament))
    assert response.context["form"].initial["blocks"] == []
    assert b"has no template" in response.content


def test_an_archived_tournament_refuses_the_days_save(host_client, three_days):
    three_days.is_archived = True
    three_days.save()
    assert _days_post(host_client, three_days, []).status_code == 423


# --- the venue step --------------------------------------------------------------


def _venue_post(client, tournament, **data):
    return client.post(_url("venue", tournament), {"prefix": "Table", **data})


@pytest.fixture
def soccer_leagues(host_client, three_days):
    _post(host_client, three_days, ["soccer_infrared", "soccer_vision", "soccer_entry_infrared"])
    return three_days


def test_tables_are_numbered_in_batches_for_the_leagues_of_their_type(host_client, soccer_leagues):
    response = _venue_post(host_client, soccer_leagues, tables_2v2=4, tables_1v1=6)
    assert response.status_code == 302
    tables = list(soccer_leagues.fields.order_by("id"))
    assert [t.name for t in tables] == [f"Table {n}" for n in range(1, 11)]
    assert [t.short_name for t in tables[:2]] == ["T1", "T2"]
    assert {t.table_type for t in tables[:4]} == {"2v2"}
    assert {t.table_type for t in tables[4:]} == {"1v1"}
    assert {lg.abbrev for lg in tables[0].leagues.all()} == {"SIR", "SV"}
    assert {lg.abbrev for lg in tables[9].leagues.all()} == {"SEIR"}


def test_a_second_batch_continues_the_numbering(host_client, soccer_leagues):
    _venue_post(host_client, soccer_leagues, tables_2v2=2)
    _venue_post(host_client, soccer_leagues, tables_2v2=1)
    assert list(soccer_leagues.fields.order_by("id").values_list("name", flat=True)) == [
        "Table 1",
        "Table 2",
        "Table 3",
    ]


def test_the_new_tables_can_get_the_daily_hours_on_every_day(host_client, soccer_leagues):
    _days_post(host_client, soccer_leagues, [], day_starts_at="09:00", day_ends_at="18:00")
    _venue_post(host_client, soccer_leagues, tables_2v2=2, fill_hours="on")
    table = soccer_leagues.fields.first()
    assert list(
        table.availability.order_by("date").values_list("date", "starts_at", "ends_at")
    ) == [(datetime.date(2026, 7, n), datetime.time(9), datetime.time(18)) for n in (1, 2, 3)]


def test_no_league_for_a_table_type_is_a_form_error(host_client, soccer_leagues):
    response = _venue_post(host_client, soccer_leagues, tables_1v1=0, tables_2v2=1)
    assert response.status_code == 302
    league_free = soccer_leagues.leagues.filter(table_type="1v1")
    league_free.delete()
    response = _venue_post(host_client, soccer_leagues, tables_1v1=2)
    assert response.status_code == 400
    assert soccer_leagues.fields.count() == 1


@pytest.mark.parametrize("bad", [{"prefix": "Table 7"}, {"prefix": ""}, {"tables_2v2": 99}])
def test_bad_venue_values_re_render_without_saving(host_client, soccer_leagues, bad):
    response = host_client.post(
        _url("venue", soccer_leagues), {"prefix": "Table", "tables_2v2": 1, **bad}
    )
    assert response.status_code == 400
    assert not soccer_leagues.fields.exists()


def test_the_venue_save_refuses_an_archived_tournament(host_client, soccer_leagues):
    soccer_leagues.is_archived = True
    soccer_leagues.save()
    assert _venue_post(host_client, soccer_leagues, tables_2v2=1).status_code == 423
    assert not soccer_leagues.fields.exists()


# --- the stage plans step --------------------------------------------------------


def _plans_post(client, tournament, leagues, **extra):
    data = {}
    for league, rounds in leagues:
        data.update({f"use_{league.pk}": "on", f"rounds_{league.pk}": rounds})
    return client.post(_url("plans", tournament), {**data, **extra})


def test_the_plans_step_labels_the_default_format_and_links_to_stage_settings(
    host_client, soccer_leagues
):
    page = host_client.get(_url("plans", soccer_leagues))
    assert b"Recommended: Swiss rounds, then Finals" in page.content
    assert b"You can change the format of each stage later in the" in page.content
    league_list = reverse("tournament:league_list", kwargs={"slug": soccer_leagues.slug})
    assert f'href="{league_list}"'.encode() in page.content


def test_the_plans_step_makes_the_templates_plan_for_each_league(host_client, soccer_leagues):
    sir, sv = soccer_leagues.leagues.filter(abbrev__in=["SIR", "SV"]).order_by("abbrev")
    response = _plans_post(host_client, soccer_leagues, [(sir, 4), (sv, 3)])
    assert response.status_code == 302
    assert [s.name for s in sir.stages.order_by("order")] == ["Swiss", "Finals"]
    assert sir.stages.get(name="Swiss").soccer_config.swiss_rounds == 4
    assert sv.stages.get(name="Swiss").soccer_config.swiss_rounds == 3
    finals = sir.stages.get(name="Finals").soccer_config
    assert (finals.knockout_format, finals.se_bracket_size) == ("bracket", 4)


def test_a_league_that_has_stages_is_left_alone(host_client, soccer_leagues):
    from core.tests.factories import StageFactory

    sir = soccer_leagues.leagues.get(abbrev="SIR")
    existing = StageFactory(league=sir)
    page = host_client.get(_url("plans", soccer_leagues))
    assert [lg.abbrev for lg in page.context["planned_leagues"]] == ["SIR"]
    assert all(row["league"].abbrev != "SIR" for row in page.context["form"].leagues)
    sv = soccer_leagues.leagues.get(abbrev="SV")
    _plans_post(host_client, soccer_leagues, [(sir, 4), (sv, 4)])
    assert list(sir.stages.all()) == [existing]
    assert sv.stages.count() == 2


def test_unticked_leagues_get_nothing_and_the_step_can_be_skipped(host_client, soccer_leagues):
    assert host_client.post(_url("plans", soccer_leagues), {}).status_code in (302, 400)
    assert not soccer_leagues.leagues.filter(stages__isnull=False).exists()


def test_swiss_rounds_are_capped_by_the_expected_teams(host_client, soccer_leagues):
    sir = soccer_leagues.leagues.get(abbrev="SIR")
    response = _plans_post(host_client, soccer_leagues, [(sir, 9)], **{f"expected_{sir.pk}": 4})
    assert response.status_code == 400
    assert "at most 3" in str(response.context["form"].errors)
    assert not sir.stages.exists()


def test_without_a_template_there_is_no_plan_to_apply(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    response = _plans_post(host_client, tournament, [(league, 3)])
    assert response.status_code == 400
    assert not league.stages.exists()


def test_the_plans_save_refuses_an_archived_tournament(host_client, soccer_leagues):
    sir = soccer_leagues.leagues.get(abbrev="SIR")
    soccer_leagues.is_archived = True
    soccer_leagues.save()
    assert _plans_post(host_client, soccer_leagues, [(sir, 3)]).status_code == 423
    assert not sir.stages.exists()


# --- people, review and finishing ------------------------------------------------


def test_the_people_step_links_and_counts(host_client, soccer_leagues):
    from core.tests.factories import TeamFactory
    from soccer.tests.factories import RefereeFactory

    TeamFactory(league=soccer_leagues.leagues.first())
    RefereeFactory.create_batch(2, tournament=soccer_leagues)
    response = host_client.get(_url("people", soccer_leagues))
    assert response.context["counts"]["teams"] == 1
    assert response.context["counts"]["referees"] == 2
    assert (
        reverse("tournament:staff_roles", kwargs={"slug": soccer_leagues.slug}).encode()
        in response.content
    )


def test_the_review_shows_the_reminder_settings_with_a_link(host_client, templated):
    response = host_client.get(_url("review", templated))
    assert response.status_code == 200
    assert b"Notification reminders" in response.content
    assert b"notifications are switched off" in response.content
    NotificationSettings.objects.create(
        tournament=templated, enabled=True, reminders_enabled=True, reminder_lead_minutes=45
    )
    response = host_client.get(_url("review", templated))
    assert b"on, 45 minutes before each match" in response.content
    assert (
        reverse("tournament:notification_settings", kwargs={"slug": templated.slug}).encode()
        in response.content
    )


def test_the_review_lists_what_was_made_and_finishes_on_the_dashboard(host_client, soccer_leagues):
    from core.tests.factories import TeamFactory
    from soccer.tests.factories import RefereeFactory

    _days_post(host_client, soccer_leagues, [])
    TeamFactory.create_batch(2, league=soccer_leagues.leagues.first())
    RefereeFactory.create_batch(3, tournament=soccer_leagues)
    page = host_client.get(_url("review", soccer_leagues))
    assert [lg.abbrev for lg in page.context["leagues"]] == ["SIR", "SV", "SEIR"]
    assert (page.context["teams"], page.context["referees"]) == (2, 3)
    assert b'Teams</a> <span class="muted">\xc2\xb7 2</span>' in page.content
    assert b'Referees</a> <span class="muted">\xc2\xb7 3</span>' in page.content
    assert page.context["open_step"].key == "venue"
    dashboard = reverse("tournament:dashboard", kwargs={"slug": soccer_leagues.slug})
    assert dashboard.encode() in page.content


def test_the_dashboard_offers_to_continue_setup_until_it_is_done(host_client, three_days):
    dashboard = reverse("tournament:dashboard", kwargs={"slug": three_days.slug})
    page = host_client.get(dashboard)
    assert page.context["continue_setup"].key == "leagues"
    assert b"Continue setup" in page.content
    _post(host_client, three_days, ["soccer_vision"])
    _days_post(host_client, three_days, [])
    assert host_client.get(dashboard).context["continue_setup"].key == "venue"
    _venue_post(host_client, three_days, tables_2v2=1)
    sv = three_days.leagues.get()
    _plans_post(host_client, three_days, [(sv, 3)])
    assert host_client.get(dashboard).context["continue_setup"] is None


def test_a_tournament_started_from_nothing_never_asks_to_continue(host_client, tournament):
    page = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert page.context["continue_setup"] is None
    assert b"Continue setup" not in page.content
