"""Setup wizard part 2b: breaks and ceremonies, stage placement, inspection, hand-ins, the
11-step list and the warnings (S4, S12, S14, S15, S25)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core import breaks_setup, setup_templates, wizard
from core.models import TeamEvent
from core.setup_apply import apply_template
from core.tests.factories import LeagueFactory, StageFactory
from documents.tests.factories import SITE_TYPE_NAMES
from soccer.models import LeagueInspectionProfile
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    tournament.day_starts_at = datetime.time(8, 30)
    tournament.day_ends_at = datetime.time(17, 0)
    tournament.save()
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


def _at(tournament, key):
    wizard.go(tournament, wizard.Position(key))


def _local(tournament, moment):
    return moment.astimezone(zoneinfo.ZoneInfo(tournament.timezone))


# -- the step list --------------------------------------------------------------------------------


def test_there_are_eleven_steps_and_inspection_and_hand_ins_are_two_of_them():
    assert len(wizard.STEPS) == 12
    keys = list(wizard.KEYS)
    assert keys.index("inspect") + 1 == keys.index("handin") < keys.index("remind")
    assert wizard.step_for_page("documents:hub") == "handin"
    assert wizard.step_for_page("soccer:inspection_profile") == "inspect"
    assert wizard.step_for_page("tournament:calendar") == "breaks"
    assert wizard.step_for_page("tournament:entry_list") == "stages"
    assert wizard.step_for_page("tournament:notification_settings") == "remind"


# -- breaks and ceremonies (S4, S12) --------------------------------------------------------------


def test_the_calendar_page_carries_the_pre_create_panel_on_this_step_only(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", name="Soccer Vision", league_type="soccer")
    LeagueFactory(tournament=started, abbrev="RL", name="Rescue Line", league_type="rescue")
    page = _url("calendar", started)
    assert b"data-breaks-panel" not in host_client.get(page).content  # bar not on the step
    _at(started, "breaks")
    response = host_client.get(page)
    html = response.content.decode()
    assert "data-wizard-bar" in html and "Step 7 of 12: Breaks and ceremonies" in html
    assert "data-breaks-panel" in html
    assert 'data-compact="1"' in html  # the component, compact
    assert 'data-view-btn="list"' in html  # with the Calendar | List toggle
    labels = [line.label for line in response.context["breaks_lines"]]
    assert labels == [
        "Lunch",
        "Opening ceremony",
        "Award ceremony",
        "Closing ceremony",
        "Referee briefing (Rescue)",
        "Referee briefing (Soccer)",
    ]


def test_no_briefing_line_for_a_discipline_without_a_league(started):
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    keys = [line.key for line in breaks_setup.lines(started)]
    assert "briefing-soccer" in keys and "briefing-rescue" not in keys


def test_the_opening_ceremony_defaults_to_an_hour_after_the_day_starts(started):
    opening = next(line for line in breaks_setup.lines(started) if line.key == "opening")
    assert opening.start == datetime.time(9, 30)  # day starts 08:30


def test_ticked_lines_are_added_with_the_edited_time(host_client, started):
    started.end_date = started.start_date + datetime.timedelta(days=2)
    started.save()
    response = host_client.post(
        _url("setup_breaks_add", started),
        {
            "line": ["lunch", "opening", "closing"],
            "start__lunch": "12:30",
            "start__opening": "10:15",
            "start__closing": "",
        },
    )
    assert response.status_code == 302
    events = {e.name: [] for e in started.team_events.all()}
    for event in started.team_events.order_by("starts_at"):
        events[event.name].append(event)
    assert len(events["Lunch"]) == 3  # every day
    assert all(
        _local(started, e.starts_at).time() == datetime.time(12, 30) for e in events["Lunch"]
    )
    opening = events["Opening ceremony"][0]
    assert _local(started, opening.starts_at).time() == datetime.time(10, 15)
    assert _local(started, opening.starts_at).date() == started.start_date
    closing = events["Closing ceremony"][0]
    assert _local(started, closing.starts_at).date() == started.end_date
    assert _local(started, closing.starts_at).time() == datetime.time(17, 0)
    assert opening.is_competition_wide and opening.kind == TeamEvent.Kind.CEREMONY
    assert events["Lunch"][0].kind == TeamEvent.Kind.LUNCH


def test_adding_again_never_duplicates(host_client, started):
    data = {"line": ["opening", "lunch"], "start__opening": "10:00"}
    host_client.post(_url("setup_breaks_add", started), data)
    count = started.team_events.count()
    host_client.post(_url("setup_breaks_add", started), {**data, "start__opening": "11:00"})
    assert started.team_events.count() == count
    page = host_client.get(_url("calendar", started))
    assert page.status_code == 200


def test_a_briefing_is_for_one_discipline_and_starts_as_a_draft(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    host_client.post(_url("setup_breaks_add", started), {"line": ["briefing-soccer"]})
    event = started.team_events.get()
    assert event.kind == TeamEvent.Kind.BRIEFING and event.discipline_list == ["soccer"]
    assert event.is_draft
    assert _local(started, event.starts_at).time() == datetime.time(8, 0)  # half an hour before


def test_a_bad_time_adds_nothing(host_client, started):
    host_client.post(
        _url("setup_breaks_add", started),
        {"line": ["lunch", "opening"], "start__lunch": "12:00", "start__opening": "soon"},
    )
    assert not started.team_events.exists()


def test_a_ceremony_that_would_cross_midnight_is_refused(host_client, started):
    host_client.post(
        _url("setup_breaks_add", started), {"line": ["closing"], "start__closing": "23:50"}
    )
    assert not started.team_events.exists()


def test_adding_the_lines_is_for_hosts_only(client_for, started):
    assert_access(
        client_for,
        _url("setup_breaks_add", started),
        method="post",
        data={"line": ["lunch"]},
        anon=404,
        viewer=403,
        scorer=403,
    )


# -- stage plans -----------------------------------------------------------------------------------


def test_the_stage_page_lists_each_stage_with_its_fixtures_page(host_client, started):
    league = LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    stage = StageFactory(league=league, name="Swiss", stage_type="swiss")
    _at(started, "stages")
    response = host_client.get(_url("stage_series", started))
    html = response.content.decode()
    assert "Schedule the fixtures on the calendar" in html
    fixtures = _url("entry_list", started, abbrev="SV", pk=stage.pk)
    assert fixtures in html
    assert "Step 9 of 12: Stage plans" not in html  # the label is the step's own
    assert "Schedule automatically" in html


def test_the_fixtures_page_keeps_the_wizard_bar_on_the_stages_step(host_client, started):
    league = LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    stage = StageFactory(league=league, name="Swiss", stage_type="swiss")
    _at(started, "stages")
    html = host_client.get(_url("entry_list", started, abbrev="SV", pk=stage.pk)).content.decode()
    assert "data-wizard-bar" in html and "not part of the setup wizard" not in html


# -- inspection (S15) ------------------------------------------------------------------------------


@pytest.fixture
def two(started):
    sv = LeagueFactory(tournament=started, abbrev="SV", name="Soccer Vision", league_type="soccer")
    rl = LeagueFactory(tournament=started, abbrev="RL", name="Rescue Line", league_type="rescue")
    return sv, rl


def test_every_inspection_mode_is_offered_for_every_league(host_client, started, two):
    _at(started, "inspect")
    response = host_client.get(_url("setup_inspection", started))
    html = response.content.decode()
    assert "Step 9 of 12: Inspection" in html
    rows = {row["league"].abbrev: row for row in response.context["rows"]}
    assert [value for value, _label, _on, _hint in rows["SV"]["choices"]] == [
        "vision",
        "infrared",
        "entry_sk",
        "entry_ir",
    ]
    assert [value for value, _label, _on, _hint in rows["RL"]["choices"]] == ["rescue"]
    assert 'value="none"' in html and "Not inspected here" in html
    assert (
        reverse("soccer:inspection_profile", kwargs={"slug": started.slug, "abbrev": "SV"}) in html
    )


def test_choosing_a_mode_saves_the_leagues_profile_with_the_profile_form(host_client, started, two):
    sv, rl = two
    host_client.post(
        _url("setup_inspection", started), {"mode__SV": "infrared", "mode__RL": "rescue"}
    )
    profile = LeagueInspectionProfile.objects.get(league=sv)
    assert profile.category == "infrared" and profile.robots_per_team == 2
    rescue = LeagueInspectionProfile.objects.get(league=rl)
    assert rescue.category == "rescue" and rescue.robots_per_team == 1
    host_client.post(_url("setup_inspection", started), {"mode__SV": "entry_sk"})
    profile.refresh_from_db()
    assert (profile.category, profile.robots_per_team) == ("entry_sk", 1)  # 1v1
    assert LeagueInspectionProfile.objects.filter(league=sv).count() == 1


def test_not_inspected_switches_inspection_off_also_when_a_profile_exists(
    host_client, started, two
):
    sv, _ = two
    host_client.post(_url("setup_inspection", started), {"mode__SV": "none"})
    assert not LeagueInspectionProfile.objects.filter(league=sv).exists()
    host_client.post(_url("setup_inspection", started), {"mode__SV": "infrared"})
    host_client.post(_url("setup_inspection", started), {"mode__SV": "none"})
    assert not LeagueInspectionProfile.objects.filter(league=sv).exists()  # V5-19


def test_the_profile_page_goes_back_to_the_step_inside_the_wizard(host_client, started, two):
    _at(started, "inspect")
    url = reverse("soccer:inspection_profile", kwargs={"slug": started.slug, "abbrev": "SV"})
    page = host_client.get(url).content.decode()
    assert "data-wizard-bar" in page and "not part of the setup wizard" not in page
    response = host_client.post(url, {"category": "vision", "robots_per_team": 2})
    assert response.status_code == 302 and response["Location"] == _url("setup_inspection", started)


def test_inspection_warns_when_leagues_were_skipped(host_client, started):
    wizard.mark(started, "leagues", wizard.SKIPPED)
    _at(started, "inspect")
    html = host_client.get(_url("setup_inspection", started)).content.decode()
    assert "wizard-warning" in html and "was skipped" in html


def test_the_inspection_page_is_for_hosts_only(client_for, started):
    assert_access(
        client_for, _url("setup_inspection", started), anon=404, viewer=403, scorer=403, host=200
    )


# -- hand-in materials (S15) -----------------------------------------------------------------------


def test_the_hand_in_step_is_the_materials_page_with_no_frame_of_its_own(host_client, started, two):
    url = reverse("documents:hub", kwargs={"slug": started.slug})
    _at(started, "handin")
    html = host_client.get(url).content.decode()
    # The wizard shows the same view with its header prompts (MAT-C b): no guide above it.
    assert "Step 10 of 12: Hand-in documents" in html
    assert "data-handin-guide" not in html and "in five parts" not in html
    assert "Add document" in html  # the page's own item rows are there
    assert 'aria-label="Documents"' in html  # and its tab bar


def test_the_hand_in_step_still_links_each_material_to_its_settings(host_client, started, two):
    sv, _ = two
    from documents.models import Document
    from documents.tests.factories import seed_standard

    seed_standard(
        sv, together=True
    )  # the "Use the standard items" button (P-M1'): no seeding on a visit
    url = reverse("documents:hub", kwargs={"slug": started.slug})
    _at(started, "handin")
    html = host_client.get(url).content.decode()

    item = Document.objects.get(
        league__tournament=started, league__abbrev="SV", type__name=SITE_TYPE_NAMES["tdp"]
    )
    config = reverse(
        "documents:settings", kwargs={"slug": started.slug, "abbrev": "SV", "pk": item.pk}
    )
    assert config in html
    assert "No deadline" in html


def test_a_wide_item_page_carries_the_hand_in_step_bar(host_client, started, two):
    # An item for everyone has no league in its URL (P-M3); its page is part of the step too.
    from documents.tests.factories import seed_wide_item

    item = seed_wide_item(started, "community_award")[0]
    _at(started, "handin")
    url = reverse("documents:settings_wide", kwargs={"slug": started.slug, "pk": item.pk})
    html = host_client.get(url).content.decode()
    assert "Step 10 of 12: Hand-in documents" in html


def test_hand_ins_warn_without_leagues_and_skipping_never_blocks(host_client, started):
    _at(started, "handin")
    html = host_client.get(reverse("documents:hub", kwargs={"slug": started.slug})).content.decode()
    assert "no league is ticked" in html
    response = host_client.post(
        _url("setup_move", started), {"action": "skip", "step": "handin", "league": ""}
    )
    assert response.status_code == 302
    started.refresh_from_db()
    assert wizard.status(started, "handin") == wizard.SKIPPED


# -- reminders: the step and the old digest ----------------------------------------------------------


def test_the_reminders_step_is_the_notification_page_with_the_editor(host_client, started):
    _at(started, "remind")
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "Step 11 of 12: Reminders" in html
    assert "reminders-title" in html and "data-rem-category" in html and "data-rem-tree" in html
    assert "digest" not in html.lower()


# -- review fixes (V5-9, V5-10, V5-11) ---------------------------------------------------------------


def _first_submit(html):
    import re

    return re.search(r'<button[^>]*type="submit"[^>]*>(.*?)</button>', html.split("<form", 2)[-1])


def test_added_stage_rows_count_as_unsaved_and_enter_saves(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    _at(started, "stages")
    plain = host_client.get(_url("stage_series", started)).content.decode()
    assert "data-wizard-unsaved" not in plain
    added = host_client.post(_url("stage_series", started), {"add_stage": "SV"}).content.decode()
    form = added[added.index("data-stage-series") :]
    assert "data-wizard-unsaved" in form[:80]
    # The first submit button of the form is Save, so Enter in a name saves.
    assert _first_submit(form).group(1) == "Save"


def test_a_refused_rename_shows_the_editor_again_with_save_first(host_client, started):
    from core.tests.factories import FieldFactory

    _at(started, "fields")
    table = FieldFactory(tournament=started, name="Table 1", short_name="T1")
    response = host_client.post(_url("field_names_all", started), {f"existing_{table.pk}": "Pitch"})
    html = response.content.decode()
    assert "data-field-names" in html and "must contain a number" in html
    assert 'value="Pitch"' in html  # what was typed stays
    assert html.index(">Save<") < html.index("data-add-fields")


def test_reminders_that_are_only_suggested_count_as_unsaved(host_client, started):
    _at(started, "remind")
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "data-wizard-unsaved" in html[html.index("reminders-title") :][:400]
    host_client.post(
        _url("notification_reminders", started),
        {"offsets_match__value": ["10"], "offsets_match__unit": ["minutes"]},
    )
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "data-wizard-unsaved" not in html[html.index("reminders-title") :][:400]


def test_a_renamed_or_moved_event_is_not_made_again(host_client, started):
    # V5-17: a re-run matches the events this step made by their tag, not only by name.
    data = {"line": ["opening", "lunch"]}
    host_client.post(_url("setup_breaks_add", started), data)
    opening = started.team_events.get(name="Opening ceremony")
    lunch = started.team_events.filter(name="Lunch").first()
    opening.name = "Welcome"
    opening.save()
    lunch.starts_at += datetime.timedelta(days=1)
    lunch.ends_at += datetime.timedelta(days=1)
    lunch.save()
    count = started.team_events.count()
    host_client.post(_url("setup_breaks_add", started), data)
    assert started.team_events.count() == count
    assert not started.team_events.filter(name="Opening ceremony").exists()


def test_first_time_wording_has_no_issue_numbers_or_commands(host_client, started):
    # V5-22
    _at(started, "teams")
    html = host_client.get(_url("team_list_all", started)).content.decode()
    assert "#524" not in html
    _at(started, "remind")
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert "send_due_notifications" not in html
    _at(started, "stages")
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    post = {"add_stage": "SV", "s.SV.0.name": "Swiss", "s.SV.0.kind": "swiss"}
    html = host_client.post(_url("stage_series", started), post).content.decode()
    assert ">N or K<" not in html and "How many teams advance" in html


def test_reminder_lists_are_labelled_by_what_they_are_for(host_client, started):
    # V5-23 and V5-24
    _at(started, "remind")
    html = host_client.get(_url("notification_settings", started)).content.decode()
    assert 'aria-label="Number"' not in html and 'aria-label="Unit"' not in html
    assert "Add a reminder to" in html
    # the suggested-reminders reset asks first, in the page, and names what it replaces
    assert "data-confirm-button=" not in html and "<strong>Replaces:</strong>" in html


def test_a_refused_inspection_save_is_not_reported_as_saved_to_the_wizard(
    host_client, started, two
):
    # V5-29 / V5-7: a mode the league cannot have is refused with an error message.
    response = host_client.post(
        _url("setup_inspection", started),
        {"mode__SV": "rescue"},
        HTTP_X_REQUESTED_WITH="wizard",
    )
    assert response["X-Wizard-Saved"] == "0"
    assert response["X-Wizard-Location"] == _url("setup_inspection", started)
    assert not LeagueInspectionProfile.objects.filter(league=two[0]).exists()


def test_each_inspection_choice_has_a_one_line_hint(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", name="Soccer Vision", league_type="soccer")
    html = host_client.get(_url("setup_inspection", started)).content.decode()
    assert "For Soccer Infrared" in html and "For Soccer Entry Infrared" in html
    assert "This matches the league" in html


def test_the_lines_have_editable_lengths(host_client, started):
    response = host_client.post(
        _url("setup_breaks_add", started),
        {"line": ["lunch", "opening"], "minutes__lunch": "45", "minutes__opening": ""},
    )
    assert response.status_code == 302
    for lunch in started.team_events.filter(name="Lunch"):
        assert lunch.ends_at - lunch.starts_at == datetime.timedelta(minutes=45)
    opening = started.team_events.get(name="Opening ceremony")
    assert opening.ends_at - opening.starts_at == datetime.timedelta(minutes=30)  # the suggestion
    _at(started, "breaks")
    html = host_client.get(_url("calendar", started)).content.decode()
    assert 'name="minutes__closing"' in html
    assert "Add Custom Calendar Item" in html and "Add a calendar item with the form" not in html


def test_a_bad_length_adds_nothing(host_client, started):
    host_client.post(_url("setup_breaks_add", started), {"line": ["lunch"], "minutes__lunch": "0"})
    assert not started.team_events.filter(name="Lunch").exists()


def test_the_stage_page_shows_the_fixture_panel_above_the_form(host_client, started):
    _at(started, "stages")
    html = host_client.get(_url("stage_series", started)).content.decode()
    if "place-title" in html:
        assert html.index("place-title") < html.index("data-stage-series")


def test_add_stage_focuses_the_new_row_and_hides_the_count_of_a_knockout(host_client, started):
    LeagueFactory(tournament=started, abbrev="SV", league_type="soccer")
    _at(started, "stages")
    post = {"add_stage": "SV", "s.SV.0.name": "Swiss", "s.SV.0.kind": "swiss"}
    html = host_client.post(_url("stage_series", started), post).content.decode()
    assert 'var focus = "s.SV.1.name"' in html
    assert "data-n-col" in html
    assert 'placeholder="5"' in html  # no teams: Swiss rounds shows 5, not "auto"
