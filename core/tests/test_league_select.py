"""The catalog league picker at /t/<slug>/leagues/select/."""

import datetime
import re
from collections import defaultdict

import pytest
from django.contrib.messages import get_messages
from django.db import IntegrityError
from django.urls import reverse

from core.league_catalog import CATALOG
from core.models import League, Stage
from core.setup import wizard
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from core.views import league as league_views
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from soccer.stages.plan import StageSpec, create_stage_plan, knockout_spec
from soccer.tests.factories import MatchFactory, RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db


def _url(tournament):
    return reverse("tournament:league_select", kwargs={"slug": tournament.slug})


def _abbrevs(tournament):
    return list(tournament.leagues.order_by("order").values_list("abbrev", flat=True))


def _rows(response):
    return {row.entry.abbrev: row for row in response.context["rows"]}


def _messages(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


_HIDDEN = re.compile(r'<input type="hidden" name="(shown|removable)" value="([^"]*)">')


def _save(client, tournament, ticked=(), page=None, confirm=False):
    """Submit the picker as a browser would: ``page``'s hidden inputs plus ``ticked``.

    ``page`` defaults to a fresh GET; pass an earlier one to submit a stale form.
    """
    page = page or client.get(_url(tournament))
    data = defaultdict(list)
    for name, value in _HIDDEN.findall(page.content.decode()):
        data[name].append(value)
    extra = {"confirm_removal": "1"} if confirm else {}
    return client.post(_url(tournament), {**data, "leagues": list(ticked), **extra})


@pytest.fixture(autouse=True)
def _wizard_runs(tournament):
    """The picker is the setup wizard's Leagues step: it is there while the wizard runs."""
    wizard.enable(tournament)


def test_catalog_lists_every_league_and_only_onstage_is_not_selectable():
    assert [(entry.abbrev, entry.selectable) for entry in CATALOG] == [
        ("SIR", True),
        ("SV", True),
        ("SESK", True),
        ("SEIR", True),
        ("SST", True),
        ("RL", True),
        ("RLE", True),
        ("RM", True),
        ("RME", True),
        ("RSIM", True),
        ("ONSTAGE", False),
        ("ONSTAGEE", False),
    ]
    assert len({entry.name for entry in CATALOG}) == len(CATALOG)
    for entry in CATALOG:
        League(name=entry.name, abbrev=entry.abbrev).clean_fields(exclude=["tournament", "order"])


def test_get_shows_soccer_and_rescue_enabled_and_onstage_coming_soon(host_client, tournament):
    response = host_client.get(_url(tournament))
    rows = _rows(response)
    assert not rows["SV"].disabled
    assert not rows["SV"].checked
    assert not rows["RL"].disabled and not rows["RL"].checked
    assert rows["ONSTAGE"].disabled and rows["ONSTAGEE"].disabled
    assert b"coming soon" in response.content


def test_ticking_creates_leagues_after_existing_ones_in_catalog_order(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="CUSTOM", order=7)
    response = host_client.post(_url(tournament), {"leagues": ["SIR", "SV"]})
    assert response.url == reverse("tournament:league_list", kwargs={"slug": tournament.slug})
    assert _abbrevs(tournament) == ["CUSTOM", "SIR", "SV"]
    vision = tournament.leagues.get(abbrev="SV")
    assert (vision.name, vision.order) == ("Soccer Vision", 9)
    assert _messages(response) == ["Added SIR, SV."]


def test_ticking_a_league_sets_it_up_from_the_catalog(host_client, tournament):
    host_client.post(_url(tournament), {"leagues": ["SIR", "SESK"]})
    infrared = tournament.leagues.get(abbrev="SIR")
    assert (infrared.catalog_key, infrared.league_type, infrared.table_type) == (
        "soccer_infrared",
        "soccer",
        "2v2",
    )
    assert (infrared.inspection_setup.category, infrared.inspection_setup.robots_per_team) == (
        "infrared",
        2,
    )
    entry = tournament.leagues.get(abbrev="SESK")
    assert (entry.table_type, entry.inspection_setup.category) == ("1v1", "entry_sk")
    assert entry.inspection_setup.robots_per_team == 1


def test_picker_deadline_applies_only_to_new_rescue_leagues(host_client, tournament):
    url = _url(tournament)
    initial = host_client.get(url).context["deadline_form"]["document_deadline"].value()
    assert initial == tournament.start_date - datetime.timedelta(weeks=3)
    host_client.post(url, {"leagues": ["RL"], "document_deadline": initial.isoformat()})
    changed = initial + datetime.timedelta(days=2)
    host_client.post(
        url, {"leagues": ["RL", "RM", "RSIM", "SV"], "document_deadline": changed.isoformat()}
    )
    assert dict(tournament.leagues.values_list("abbrev", "document_defaults__deadline")) == {
        "RL": initial,
        "RM": changed,
        "RSIM": changed,
        "SV": None,
    }


def test_picker_checks_deadline_before_making_changes(host_client, tournament):
    vision = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    response = host_client.post(
        _url(tournament),
        {
            "leagues": ["RL"],
            "shown": vision.pk,
            "removable": vision.pk,
            "document_deadline": "2027-02-29",
        },
    )
    assert "document_deadline" in response.context["deadline_form"].errors
    assert _abbrevs(tournament) == ["SV"]


def test_ticked_soccer_leagues_get_the_soccer_scoring_defaults(host_client, tournament):
    host_client.post(_url(tournament), {"leagues": ["SIR", "RL"]})
    soccer = tournament.leagues.get(abbrev="SIR")
    assert (soccer.points_win, soccer.points_draw, soccer.points_loss) == (3, 1, 0)
    assert soccer.bye_home_goals == 10
    rescue = tournament.leagues.get(abbrev="RL")
    assert (rescue.points_win, rescue.points_draw, rescue.points_loss) == (None, None, None)


def test_a_league_made_by_hand_under_a_retired_name_is_recognised(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="LW", name="Soccer Lightweight")
    row = _rows(host_client.get(_url(tournament)))["SIR"]
    assert row.checked and row.league.abbrev == "LW"
    # A key beats a name: this league says it is Vision whatever it is called.
    LeagueFactory(
        tournament=tournament, abbrev="X", name="Soccer Infrared", catalog_key="soccer_vision"
    )
    rows = _rows(host_client.get(_url(tournament)))
    assert rows["SV"].league.abbrev == "X"
    assert rows["SIR"].league.abbrev == "LW"


def test_existing_catalog_leagues_show_ticked_and_resubmitting_is_a_no_op(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    assert _rows(host_client.get(_url(tournament)))["SV"].checked
    response = host_client.post(_url(tournament), {"leagues": ["SV"]})
    assert _abbrevs(tournament) == ["SV"]
    assert _messages(response) == ["No changes to the leagues."]


def test_unticking_an_unused_league_deletes_it(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    LeagueFactory(tournament=tournament, abbrev="SIR", name="Soccer Infrared")
    response = _save(host_client, tournament, ["SIR"])
    assert _abbrevs(tournament) == ["SIR"]
    assert _messages(response) == ["Removed SV."]


@pytest.mark.parametrize(
    ("make_usage", "reason"),
    [
        (lambda league: TeamFactory(league=league), "1 team"),
        (lambda league: TeamFactory.create_batch(2, league=league), "2 teams"),
        (lambda league: StageEntryFactory(stage=StageFactory(league=league)), "1 team in a stage"),
        (lambda league: MatchFactory(stage=StageFactory(league=league)), "1 match"),
        (
            lambda league: RescueRunFactory(stage=StageFactory(league=league, league_app="rescue")),
            "1 Rescue run",
        ),
        (
            lambda league: RescueMapFactory(stage=StageFactory(league=league, league_app="rescue")),
            "1 Rescue map",
        ),
    ],
)
def test_a_league_in_use_is_locked(host_client, tournament, make_usage, reason):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    make_usage(league)
    row = _rows(host_client.get(_url(tournament)))["SV"]
    assert row.checked
    assert row.disabled
    assert reason in row.blocked and row.blocked.startswith("In use: ")
    # A disabled box is never posted: the league must survive its absence.
    _save(host_client, tournament)
    assert _abbrevs(tournament) == ["SV"]


def test_a_league_locked_when_the_page_loaded_survives_once_it_is_free(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    team = TeamFactory(league=league)
    referee = RefereeFactory(tournament=tournament)
    referee.league_eligibilities.create(league=league)
    page = host_client.get(_url(tournament))
    assert _rows(page)["SV"].disabled
    team.delete()  # e.g. in another tab: SV is free now, but its box was locked
    response = _save(host_client, tournament, ["SIR"], page=page)
    assert _abbrevs(tournament) == ["SV", "SIR"]
    assert referee.league_eligibilities.count() == 1
    assert _messages(response) == ["Added SIR."]


def test_unticking_a_league_that_got_a_team_since_the_page_loaded_says_why_it_stays(
    host_client, tournament
):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    page = host_client.get(_url(tournament))
    assert not _rows(page)["SV"].disabled
    TeamFactory(league=league)
    response = _save(host_client, tournament, page=page)
    assert _abbrevs(tournament) == ["SV"]
    assert _messages(response) == ["Kept SV: in use since the page loaded."]


def test_a_league_added_since_the_page_loaded_is_kept(host_client, tournament):
    page = host_client.get(_url(tournament))
    assert not _rows(page)["SV"].checked
    # A co-host makes it by hand; it matches the SV row by name.
    league = LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer Vision")
    referee = RefereeFactory(tournament=tournament)
    referee.league_eligibilities.create(league=league)
    response = _save(host_client, tournament, ["SIR"], page=page)
    assert _abbrevs(tournament) == ["SO", "SIR"]
    assert referee.league_eligibilities.count() == 1
    assert _messages(response) == ["Added SIR.", "Kept SO: added since the page loaded."]


def test_empty_stages_and_a_linked_table_do_not_lock_a_league(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    create_stage_plan(
        league,
        [StageSpec("Swiss", "swiss", swiss_rounds=3), StageSpec("Final", "round_robin", rr_legs=1)],
    )
    FieldFactory(tournament=tournament).leagues.add(league)
    row = _rows(host_client.get(_url(tournament)))["SV"]
    assert row.checked and not row.disabled and row.blocked == ""


def test_unticking_a_soccer_league_whose_stages_the_wizard_made_removes_it_with_them(
    host_client, tournament
):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    LeagueFactory(tournament=tournament, abbrev="SIR", name="Soccer Infrared")
    stages = create_stage_plan(
        league,
        [StageSpec("Swiss", "swiss", swiss_rounds=3), knockout_spec("Finals", None, 4)],
    )
    asked = _save(host_client, tournament, ["SIR"])
    assert _abbrevs(tournament) == ["SIR", "SV"] or _abbrevs(tournament) == ["SV", "SIR"]
    assert "2 stages" in asked.content.decode()
    response = _save(host_client, tournament, ["SIR"], confirm=True)
    assert _abbrevs(tournament) == ["SIR"]
    assert _messages(response) == ["Removed SV."]
    assert not Stage.objects.filter(pk__in=[s.pk for s in stages]).exists()


def test_a_soccer_league_with_stage_entries_stays_locked_with_its_stages(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    swiss, _finals = create_stage_plan(
        league, [StageSpec("Swiss", "swiss", swiss_rounds=3), knockout_spec("Finals", None, 4)]
    )
    StageEntryFactory(stage=swiss)
    row = _rows(host_client.get(_url(tournament)))["SV"]
    assert row.disabled and "1 team in a stage" in row.blocked
    _save(host_client, tournament)
    assert _abbrevs(tournament) == ["SV"]
    assert league.stages.count() == 2


def test_unticking_a_planned_bracket_with_no_team_in_it_removes_the_league(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    stage = StageFactory(league=league)
    MatchFactory(stage=stage, home_team=None, away_team=None, code="SOC#2:F")
    asked = _save(host_client, tournament)
    assert _abbrevs(tournament) == ["SV"]  # V5-4: a stage means setup, so it asks first
    assert "1 stage" in asked.content.decode()
    response = _save(host_client, tournament, confirm=True)
    assert _abbrevs(tournament) == []
    assert _messages(response) == ["Removed SV."]


def test_unticking_a_catalog_made_rescue_league_removes_it_with_its_stages(host_client, tournament):
    from rescue.models import RescueLeagueConfig

    _save(host_client, tournament, ["RL", "SIR"])
    rescue = tournament.leagues.get(abbrev="RL")
    assert rescue.stages.count() == 1  # provisioned, still empty
    row = _rows(host_client.get(_url(tournament)))["RL"]
    assert row.checked and not row.disabled
    response = _save(host_client, tournament, ["SIR"])
    assert _abbrevs(tournament) == ["SIR"]
    assert _messages(response) == ["Removed RL."]
    assert not RescueLeagueConfig.objects.filter(league_id=rescue.pk).exists()
    assert not Stage.objects.filter(league_id=rescue.pk).exists()


def test_unticking_a_rescue_league_with_a_custom_deadline_asks_first(host_client, tournament):
    chosen = tournament.start_date - datetime.timedelta(days=10)
    host_client.post(_url(tournament), {"leagues": ["RL"], "document_deadline": chosen})
    asked = _save(host_client, tournament)
    assert asked.context["removal_confirm"][0][0] == tournament.leagues.get()
    _save(host_client, tournament, confirm=True)
    assert not tournament.leagues.exists()


def test_a_catalog_made_rescue_league_with_a_team_stays_locked(host_client, tournament):
    _save(host_client, tournament, ["RL"])
    TeamFactory(league=tournament.leagues.get(abbrev="RL"))
    row = _rows(host_client.get(_url(tournament)))["RL"]
    assert row.disabled and "1 team" in row.blocked


def test_a_catalog_made_rescue_league_with_a_designed_map_stays_locked(host_client, tournament):
    _save(host_client, tournament, ["RL"])
    stage = tournament.leagues.get(abbrev="RL").stages.first()
    RescueMapFactory(stage=stage)
    row = _rows(host_client.get(_url(tournament)))["RL"]
    assert row.disabled and "1 Rescue map" in row.blocked
    _save(host_client, tournament)
    assert _abbrevs(tournament) == ["RL"]


def test_referee_eligibility_does_not_lock(host_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    RefereeFactory(tournament=tournament).league_eligibilities.create(league=league)
    _save(host_client, tournament)
    assert _abbrevs(tournament) == ["SV"]  # it asks first (V5-4)
    _save(host_client, tournament, confirm=True)
    assert _abbrevs(tournament) == []


def test_a_team_added_after_the_counts_were_read_keeps_the_league(
    host_client, tournament, monkeypatch
):
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    page = host_client.get(_url(tournament))
    real_picker_rows = league_views._picker_rows

    def picker_rows_then_a_team_arrives(*args, **kwargs):
        result = real_picker_rows(*args, **kwargs)
        TeamFactory(league=league)
        return result

    monkeypatch.setattr(league_views, "_picker_rows", picker_rows_then_a_team_arrives)
    response = _save(host_client, tournament, page=page)
    assert _abbrevs(tournament) == ["SV"]
    assert _messages(response) == ["Kept SV: in use since the page loaded."]


def test_a_league_matches_by_name_when_its_abbrev_differs(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="SO", name="soccer open")
    response = host_client.get(_url(tournament))
    row = _rows(response)["SV"]
    assert row.checked
    assert row.abbrev == "SO"
    assert response.context["custom_leagues"] == []
    _save(host_client, tournament, ["SV"], page=response)
    assert _abbrevs(tournament) == ["SO"]


def test_custom_leagues_are_listed_and_left_alone(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    response = host_client.get(_url(tournament))
    assert [league.abbrev for league in response.context["custom_leagues"]] == ["IR"]
    _save(host_client, tournament, page=response)
    assert _abbrevs(tournament) == ["IR"]


def test_a_taken_name_blocks_the_entry_and_a_forced_tick_creates_nothing(host_client, tournament):
    # Claimed by Infrared through its key, so the SV code is taken by another entry's league.
    LeagueFactory(
        tournament=tournament, abbrev="SV", name="My league", catalog_key="soccer_infrared"
    )
    row = _rows(host_client.get(_url(tournament)))["SV"]
    assert row.disabled
    assert "SV (My league) already uses" in row.blocked

    response = host_client.post(_url(tournament), {"leagues": ["SV", "SESK"]})
    assert response.status_code == 200
    assert "Can't add Soccer Vision" in response.context["errors"][0]
    assert _rows(response)["SESK"].checked  # the host's ticks survive the re-render
    assert _abbrevs(tournament) == ["SV"]


def test_tampered_ticks_for_disabled_or_unknown_entries_are_ignored(host_client, tournament):
    host_client.post(_url(tournament), {"leagues": ["ONSTAGE", "ONSTAGEE", "NOPE"]})
    assert _abbrevs(tournament) == []


def test_a_coming_soon_league_that_exists_is_never_deleted(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="ONSTAGE", name="OnStage")
    row = _rows(host_client.get(_url(tournament)))["ONSTAGE"]
    assert (row.checked, row.disabled) == (True, True)
    _save(host_client, tournament)
    assert _abbrevs(tournament) == ["ONSTAGE"]


def test_a_coming_soon_league_that_exists_says_where_to_change_it(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="ONSTAGE", name="OnStage")
    response = host_client.get(_url(tournament))
    rows = _rows(response)
    assert "Edit or delete it from the league list" in rows["ONSTAGE"].note
    assert rows["ONSTAGEE"].note == ""
    body = response.content.decode()
    line = body[body.index('id="league-ONSTAGE"') : body.index('id="league-ONSTAGEE"')]
    assert 'aria-describedby="league-ONSTAGE-note"' in line
    assert "coming soon" not in line
    assert "coming soon" in body  # still on the leagues that do not exist yet


def test_a_create_race_re_renders_instead_of_500(host_client, tournament, monkeypatch):
    def raise_integrity_error(*args, **kwargs):
        raise IntegrityError

    monkeypatch.setattr(League, "save", raise_integrity_error)
    response = host_client.post(_url(tournament), {"leagues": ["SV"]})
    assert response.status_code == 200
    assert "just happened" in response.context["errors"][0]
    assert _abbrevs(tournament) == []


def test_outside_the_wizard_the_picker_sends_the_host_to_the_leagues_page(host_client, tournament):
    wizard.close(tournament)
    response = host_client.get(_url(tournament))
    assert response.url == reverse("tournament:league_list", kwargs={"slug": tournament.slug})


@pytest.mark.parametrize(
    ("abbrev", "subleague"),
    [
        ("RL", "line"),
        ("RLE", "line_entry"),
        ("RM", "maze"),
        ("RME", "maze_entry"),
        ("RSIM", "simulation"),
    ],
)
def test_ticking_a_rescue_variant_creates_a_working_rescue_league(
    host_client, tournament, abbrev, subleague
):
    response = host_client.post(_url(tournament), {"leagues": [abbrev]})
    assert response.status_code == 302
    league = tournament.leagues.get()
    assert (league.abbrev, league.league_type) == (abbrev, "rescue")
    assert league.catalog_key.startswith("rescue_")
    assert league.rescue_config.subleague == subleague
    assert sorted(league.stages.values_list("name", flat=True)) == ["Main competition"]
    page = host_client.get(
        reverse("tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": abbrev})
    )
    assert page.status_code == 200
    # Back on the picker the league is a real row, ticked and not "coming soon".
    assert _rows(host_client.get(_url(tournament)))[abbrev].checked


def test_a_created_rescue_league_is_not_locked_by_its_provisioned_stages(host_client, tournament):
    """Its two empty stages are not use; see the unticking tests above."""
    host_client.post(_url(tournament), {"leagues": ["RL"]})
    row = _rows(host_client.get(_url(tournament)))["RL"]
    assert (row.checked, row.disabled) == (True, False)


def test_unticking_a_league_with_referee_setup_asks_and_lists_it_first(host_client, tournament):
    # V5-4: a plain league (no stages) with a referee eligibility still asks.
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    RefereeLeagueEligibilityFactory(referee=RefereeFactory(tournament=tournament), league=league)
    asked = _save(host_client, tournament)
    body = asked.content.decode()
    assert _abbrevs(tournament) == ["SV"]
    assert "1 referee eligibility" in body
    assert "Remove and save" in body
    assert _messages(_save(host_client, tournament, confirm=True)) == ["Removed SV."]
    assert _abbrevs(tournament) == []


def test_catalog_rows_name_the_events_wording_and_custom_leagues_are_marked(
    host_client, tournament
):
    """W-16: a host looking for "1vs1 Lightweight" finds it, and sees custom leagues as such."""
    LeagueFactory(tournament=tournament, name="2vs2 Vision", abbrev="V2")
    html = host_client.get(_url(tournament)).content.decode()
    assert "also called 1vs1 Lightweight" in html
    assert "Your own leagues" in html and "custom" in html
