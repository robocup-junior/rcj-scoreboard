"""The catalog league picker at /t/<slug>/leagues/select/."""

import re
from collections import defaultdict

import pytest
from django.db import IntegrityError
from django.db.models import Max
from django.urls import reverse

from core.league_catalog import CATALOG
from core.models import League, Stage
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)
from core.views import league as league_views
from rescue.models import RescueLeagueConfig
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
    """The messages this response queued (earlier ones the client never read stay out)."""
    return [str(m) for m in response.wsgi_request._messages._queued_messages]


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


_BY_ABBREV = {entry.abbrev: entry for entry in CATALOG}


def _catalog_league(tournament, abbrev, **fields):
    """A league the picker recognises as the catalog entry ``abbrev``."""
    order = (tournament.leagues.aggregate(last=Max("order"))["last"] or 0) + 1
    return LeagueFactory(
        tournament=tournament, abbrev=abbrev, name=_BY_ABBREV[abbrev].name, order=order, **fields
    )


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


def test_ticking_sets_up_soccer_and_rescue_leagues_from_the_catalog(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="CUSTOM", order=7)
    page = host_client.get(_url(tournament))
    rows = _rows(page)
    assert not rows["SV"].disabled and not rows["SV"].checked
    assert not rows["RL"].disabled and not rows["RL"].checked
    assert rows["ONSTAGE"].disabled and rows["ONSTAGEE"].disabled
    assert b"coming soon" in page.content

    ticked = ["SIR", "SV", "SESK", "RL", "RLE", "RM", "RME", "RSIM"]
    response = host_client.post(_url(tournament), {"leagues": ticked})
    assert response.url == reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    abbrevs = _abbrevs(tournament)
    assert abbrevs[0] == "CUSTOM", "after the existing ones"
    assert sorted(abbrevs[1:]) == sorted(ticked)
    assert list(tournament.leagues.order_by("order").values_list("order", flat=True)) == list(
        range(7, 7 + 1 + len(ticked))
    )
    [added] = _messages(response)
    assert sorted(added.removeprefix("Added ").removesuffix(".").split(", ")) == sorted(ticked)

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
    assert (infrared.points_win, infrared.points_draw, infrared.points_loss) == (3, 1, 0)
    assert infrared.bye_home_goals == 10

    for abbrev, subleague in [
        ("RL", "line"),
        ("RLE", "line_entry"),
        ("RM", "maze"),
        ("RME", "maze_entry"),
        ("RSIM", "simulation"),
    ]:
        league = tournament.leagues.get(abbrev=abbrev)
        assert league.league_type == "rescue", abbrev
        assert league.catalog_key.startswith("rescue_"), abbrev
        assert league.rescue_config.subleague == subleague, abbrev
        assert (league.points_win, league.points_draw, league.points_loss) == (None,) * 3
        assert sorted(league.stages.values_list("name", flat=True)) == ["Main competition"]

    # Back on the picker they are real rows, ticked; the provisioned stage is not use, but a
    # designed map is.
    rows = _rows(host_client.get(_url(tournament)))
    assert all(rows[abbrev].checked for abbrev in ticked)
    assert (rows["RL"].checked, rows["RL"].disabled) == (True, False)
    RescueMapFactory(stage=tournament.leagues.get(abbrev="RL").stages.get())
    row = _rows(host_client.get(_url(tournament)))["RL"]
    assert row.disabled and "1 Rescue map" in row.blocked


_USAGES = [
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
]


def test_a_league_in_use_is_locked_and_survives_the_save(host_client, tournament):
    abbrevs = [entry.abbrev for entry in CATALOG[: len(_USAGES)]]
    for abbrev, (make_usage, _reason) in zip(abbrevs, _USAGES, strict=True):
        make_usage(_catalog_league(tournament, abbrev))
    rows = _rows(host_client.get(_url(tournament)))
    for abbrev, (_make, reason) in zip(abbrevs, _USAGES, strict=True):
        row = rows[abbrev]
        assert row.checked and row.disabled, abbrev
        assert reason in row.blocked and row.blocked.startswith("In use: "), abbrev
    # A disabled box is never posted: the league must survive its absence.
    _save(host_client, tournament)
    assert _abbrevs(tournament) == abbrevs


def test_a_page_that_went_stale_before_the_save_keeps_what_changed_meanwhile(
    host_client, tournament, monkeypatch
):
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

    # Locked when the page loaded, free by the save: its box was never posted, so it stays.
    team = TeamFactory(league=league)
    page = host_client.get(_url(tournament))
    assert _rows(page)["SV"].disabled
    team.delete()  # e.g. in another tab
    _save(host_client, tournament, ["SIR"], page=page)
    assert _abbrevs(tournament) == ["SO", "SIR"]
    assert referee.league_eligibilities.count() == 1

    # Free when the page loaded, a team by the save: unticking says why it stays.
    page = host_client.get(_url(tournament))
    assert not _rows(page)["SV"].disabled
    TeamFactory(league=league)
    response = _save(host_client, tournament, ["SIR"], page=page)
    assert _abbrevs(tournament) == ["SO", "SIR"]
    assert _messages(response) == ["Kept SO: in use since the page loaded."]

    # Same when the team arrives after the counts were read.
    other = _catalog_league(tournament, "SEIR")
    page = host_client.get(_url(tournament))
    real_picker_rows = league_views._picker_rows

    def picker_rows_then_a_team_arrives(*args, **kwargs):
        result = real_picker_rows(*args, **kwargs)
        TeamFactory(league=other)
        return result

    monkeypatch.setattr(league_views, "_picker_rows", picker_rows_then_a_team_arrives)
    response = _save(host_client, tournament, ["SIR"], page=page)
    assert "SEIR" in _abbrevs(tournament)
    assert "Kept SEIR: in use since the page loaded." in _messages(response)


def test_unticking_removes_an_unused_league_and_asks_before_removing_setup(host_client, tournament):
    _catalog_league(tournament, "SIR")
    _catalog_league(tournament, "SV")
    response = _save(host_client, tournament, ["SIR"])
    assert _abbrevs(tournament) == ["SIR"]
    assert _messages(response) == ["Removed SV."]

    # Stages the wizard made and a linked table are not use; a referee eligibility does not lock.
    sesk = _catalog_league(tournament, "SESK")
    stages = create_stage_plan(
        sesk,
        [StageSpec("Swiss", "swiss", swiss_rounds=3), knockout_spec("Finals", None, 4)],
    )
    FieldFactory(tournament=tournament).leagues.add(sesk)
    # A planned bracket with no team in it.
    seir = _catalog_league(tournament, "SEIR")
    MatchFactory(stage=StageFactory(league=seir), home_team=None, away_team=None, code="SOC#2:F")
    sst = _catalog_league(tournament, "SST")
    RefereeLeagueEligibilityFactory(referee=RefereeFactory(tournament=tournament), league=sst)
    rows = _rows(host_client.get(_url(tournament)))
    for abbrev in ("SESK", "SEIR", "SST"):
        assert rows[abbrev].checked and not rows[abbrev].disabled, abbrev
        assert rows[abbrev].blocked == "", abbrev

    asked = _save(host_client, tournament, ["SIR"])  # V5-4: setup means it asks first
    body = asked.content.decode()
    assert sorted(_abbrevs(tournament)) == ["SEIR", "SESK", "SIR", "SST"]
    assert "2 stages" in body and "1 stage" in body
    assert "1 referee eligibility" in body
    assert "Remove and save" in body
    response = _save(host_client, tournament, ["SIR"], confirm=True)
    assert _abbrevs(tournament) == ["SIR"]
    assert _messages(response) == ["Removed SESK, SEIR, SST."]
    assert not Stage.objects.filter(pk__in=[s.pk for s in stages]).exists()

    # A rescue league the picker made goes with its stages, without asking.
    _save(host_client, tournament, ["SIR", "RL"])
    rescue = tournament.leagues.get(abbrev="RL")
    response = _save(host_client, tournament, ["SIR"])
    assert _abbrevs(tournament) == ["SIR"]
    assert _messages(response) == ["Removed RL."]
    assert not RescueLeagueConfig.objects.filter(league_id=rescue.pk).exists()
    assert not Stage.objects.filter(league_id=rescue.pk).exists()


def test_leagues_made_by_hand_are_recognised_and_coming_soon_ones_stay(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="LW", name="Soccer Lightweight")
    LeagueFactory(tournament=tournament, abbrev="SO", name="soccer open")
    LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    LeagueFactory(tournament=tournament, abbrev="ONSTAGE", name="OnStage")
    LeagueFactory(tournament=tournament, name="2vs2 Vision", abbrev="V2")
    response = host_client.get(_url(tournament))
    rows = _rows(response)
    assert rows["SIR"].checked and rows["SIR"].league.abbrev == "LW", "a retired name"
    assert rows["SV"].checked and rows["SV"].abbrev == "SO", "by name when the abbrev differs"
    assert sorted(league.abbrev for league in response.context["custom_leagues"]) == ["IR", "V2"]
    html = response.content.decode()
    assert "also called 1vs1 Lightweight" in html  # W-16: the event's wording is found
    assert "Your own leagues" in html and "custom" in html
    # A key beats a name: this league says it is Vision whatever it is called.
    LeagueFactory(
        tournament=tournament, abbrev="X", name="Soccer Infrared", catalog_key="soccer_vision"
    )
    rows = _rows(host_client.get(_url(tournament)))
    assert rows["SV"].league.abbrev == "X"
    assert rows["SIR"].league.abbrev == "LW"

    # A coming-soon league that exists is never deleted, and says where to change it.
    assert (rows["ONSTAGE"].checked, rows["ONSTAGE"].disabled) == (True, True)
    assert rows["ONSTAGE"].note and rows["ONSTAGEE"].note == ""
    line = html[html.index('id="league-ONSTAGE"') : html.index('id="league-ONSTAGEE"')]
    assert 'aria-describedby="league-ONSTAGE-note"' in line
    assert "coming soon" not in line
    assert "coming soon" in html  # still on the leagues that do not exist yet

    # Saving what the page shows leaves custom leagues and recognised ones alone.
    before = sorted(_abbrevs(tournament))
    _save(host_client, tournament, ["SIR", "SV"], page=response)
    assert sorted(_abbrevs(tournament)) == before
    response = host_client.post(_url(tournament), {"leagues": ["SIR", "SV"]})
    assert _messages(response) == ["No changes to the leagues."]


def test_ticks_that_cannot_be_applied_create_nothing(host_client, tournament, monkeypatch):
    # Tampered ticks for disabled or unknown entries are ignored.
    host_client.post(_url(tournament), {"leagues": ["ONSTAGE", "ONSTAGEE", "NOPE"]})
    assert _abbrevs(tournament) == []

    # A create race re-renders instead of a 500.
    def raise_integrity_error(*args, **kwargs):
        raise IntegrityError

    with monkeypatch.context() as patch:
        patch.setattr(League, "save", raise_integrity_error)
        response = host_client.post(_url(tournament), {"leagues": ["SV"]})
    assert response.status_code == 200
    assert "just happened" in response.context["errors"][0]
    assert _abbrevs(tournament) == []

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
