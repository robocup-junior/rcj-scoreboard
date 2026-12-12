"""The wizard's Stages page: the third-place tick and "Copy from league" (P-S2)."""

import re
from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.setup import wizard
from core.tests.factories import LeagueFactory, StageEntryFactory, TeamFactory
from soccer.models import Match
from soccer.stages import series

pytestmark = pytest.mark.django_db


def _url(tournament):
    return reverse("tournament:stage_series", kwargs={"slug": tournament.slug})


@pytest.fixture
def two_leagues(tournament):
    wizard.enable(tournament)
    mine = LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest", order=1)
    other = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry", order=2)
    series.apply_series(
        other,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=3),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
        ],
    )
    return mine, other


def test_only_the_last_knockout_row_shows_the_tick(host_client, two_leagues):
    html = host_client.get(_url(two_leagues[0].tournament)).content.decode()
    # SE has a Final: its tick is shown (checked) and enabled; SR has no row with a knockout.
    assert 'name="s.SE.1.third" value="1" checked' in html
    assert 'name="s.SE.0.third" value="1" checked disabled' in html  # hidden and not posted
    assert 'name="s.SE.1.third_seen" value="1">' in html  # enabled: not "disabled"
    assert 'name="s.SE.0.third_seen" value="1" disabled' in html


def test_copy_first_shows_what_it_replaces_then_replaces(host_client, two_leagues):
    mine, _ = two_leagues
    series.apply_series(mine, [series.Row(name="Old", kind=series.SWISS, rounds=2)])
    data = {"copy_source.SR": "SE", "copy_preview": "SR"}
    page = host_client.post(_url(mine.tournament), data).content.decode()
    assert "Replaces SR" in page and "1 stage: Old (2 rounds)." in page
    assert [s.name for s in mine.stages.all()] == ["Old"]  # nothing changed yet
    assert (
        'class="alert alert-warning" role="alert" data-copy-preview' in page
    )  # no fixtures: amber
    host_client.post(_url(mine.tournament), {"copy_source.SR": "SE", "copy_confirm": "SR"})
    assert [s.name for s in mine.stages.order_by("order")] == ["Swiss", "Final"]


def test_copy_source_is_a_single_choice_pick_list_with_the_previewed_league_checked(
    host_client, two_leagues
):
    mine, _ = two_leagues
    page = host_client.get(_url(mine.tournament)).content.decode()
    assert "data-picklist" in page and 'type="radio" name="copy_source.SR" value="SE"' in page
    posted = {"copy_source.SR": "SE", "copy_preview": "SR"}
    page = host_client.post(_url(mine.tournament), posted).content.decode()
    row = re.search(r'<input[^>]*name="copy_source.SR"[^>]*>', page).group(0)
    assert "checked" in row


def test_the_preview_warns_in_red_when_fixtures_exist(host_client, two_leagues):
    mine, _ = two_leagues
    _ = [TeamFactory(league=mine, seed=i) for i in range(1, 5)]
    series.apply_series(mine, [series.Row(name="Swiss", kind=series.SWISS, rounds=2)])
    assert Match.objects.filter(stage__league=mine).exists()
    page = host_client.post(
        _url(mine.tournament), {"copy_source.SR": "SE", "copy_preview": "SR"}
    ).content.decode()
    assert 'class="alert alert-danger" role="alert" data-copy-preview' in page
    assert "deleted with their stages" in page


def test_a_league_of_another_type_is_not_offered_and_not_accepted(host_client, two_leagues):
    mine, _ = two_leagues
    rescue = LeagueFactory(tournament=mine.tournament, abbrev="RL", league_type="rescue", order=9)
    series.apply_series(mine, [series.Row(name="Old", kind=series.SWISS, rounds=2)])
    page = host_client.get(_url(mine.tournament)).content.decode()
    assert 'value="RL"' not in page
    response = host_client.post(
        _url(mine.tournament), {"copy_source.SR": rescue.abbrev, "copy_confirm": "SR"}
    )
    assert response.status_code == 302
    assert [s.name for s in mine.stages.all()] == ["Old"]


def test_save_league_only_writes_its_block(host_client, two_leagues):
    mine, other = two_leagues
    previous = list(other.stages.values_list("name", flat=True))
    response = host_client.post(
        _url(mine.tournament),
        {
            "save_league": mine.abbrev,
            f"s.{mine.abbrev}.0.name": "New first stage",
            f"s.{mine.abbrev}.0.kind": "swiss",
            f"s.{mine.abbrev}.0.rounds": "3",
            f"s.{other.abbrev}.0.name": "Must not save",
            f"s.{other.abbrev}.0.kind": "swiss",
            f"s.{other.abbrev}.0.rounds": "3",
        },
    )
    assert response.status_code == 302
    assert list(mine.stages.values_list("name", flat=True)) == ["New first stage"]
    assert list(other.stages.values_list("name", flat=True)) == previous


def test_a_refused_save_marks_only_that_leagues_form_unsaved(host_client, two_leagues):
    # The wizard bar posts every form marked unsaved on Continue: SR (no stages) shows its
    # pre-filled "Swiss" row and must not be marked, or Continue would create that stage.
    mine, other = two_leagues
    page = host_client.post(
        _url(mine.tournament),
        {"save_league": other.abbrev, f"s.{other.abbrev}.0.id": "", f"s.{other.abbrev}.0.name": ""},
    ).content.decode()
    assert "give the stage a name" in page
    forms = dict(re.findall(r'<form [^>]*id="series-form-(\d+)"([^>]*)>', page))
    assert "data-wizard-unsaved" in forms[str(other.pk)]
    assert "data-wizard-unsaved" not in forms[str(mine.pk)]
    assert not mine.stages.exists()


class _Form(HTMLParser):
    """The fields one ``<form id=...>`` posts as a browser would: enabled named inputs, ticked
    boxes only, no buttons."""

    def __init__(self, form_id):
        super().__init__()
        self.form_id, self.inside, self.data = form_id, False, {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.inside = a.get("id") == self.form_id
        if not self.inside or tag != "input" or "name" not in a or "disabled" in a:
            return
        kind = a.get("type", "text")
        if kind in ("submit", "button") or (kind in ("checkbox", "radio") and "checked" not in a):
            return
        self.data[a["name"]] = a.get("value", "")


def _posted_by(page, league):
    form = _Form(f"series-form-{league.pk}")
    form.feed(page)
    return form.data


@pytest.mark.parametrize(("typed", "marked"), [(False, False), (True, True)])
def test_a_copy_preview_marks_the_form_unsaved_only_when_the_host_changed_it(
    host_client, two_leagues, typed, marked
):
    # SR has no stages: its untouched pre-filled "Swiss" row must not be saved by the wizard
    # bar's Continue after "Show what it replaces".
    mine, _ = two_leagues
    data = _posted_by(host_client.get(_url(mine.tournament)).content.decode(), mine)
    if typed:
        data["s.SR.0.name"] = "Opening"
    page = host_client.post(_url(mine.tournament), {**data, "copy_preview": "SR"}).content.decode()
    assert "data-copy-preview" in page
    form = re.search(rf'<form [^>]*id="series-form-{mine.pk}"[^>]*>', page).group(0)
    assert ("data-wizard-unsaved" in form) is marked
    assert not mine.stages.exists()


@pytest.mark.parametrize(("typed", "marked"), [(False, False), (True, True)])
def test_add_stage_then_remove_marks_the_form_unsaved_only_when_the_host_changed_it(
    host_client, two_leagues, typed, marked
):
    # Add stage, then Remove on the new row: SR's untouched pre-filled "Swiss" is back as it was,
    # and the wizard bar's Continue must not save it.
    mine, _ = two_leagues
    data = _posted_by(host_client.get(_url(mine.tournament)).content.decode(), mine)
    if typed:
        data["s.SR.0.name"] = "Opening"
    added = host_client.post(_url(mine.tournament), {**data, "add_stage": "SR"}).content.decode()
    data = _posted_by(added, mine)
    page = host_client.post(_url(mine.tournament), {**data, "remove_row": "SR.1"}).content.decode()
    assert "s.SR.1.name" not in _posted_by(page, mine)
    form = re.search(rf'<form [^>]*id="series-form-{mine.pk}"[^>]*>', page).group(0)
    assert ("data-wizard-unsaved" in form) is marked
    assert not mine.stages.exists()


def test_finals_follow_the_entries_of_a_populated_first_stage(host_client, tournament):
    # 16 league teams, but the saved Swiss plays with 4 entries: "Add stage" suggests the Final
    # (up to 5 teams), not the bracket of 4 for 16.
    wizard.enable(tournament)
    league = LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest", order=1)
    teams = [TeamFactory(league=league, seed=i) for i in range(1, 17)]
    series.apply_series(
        league, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)], with_teams=False
    )
    stage = league.stages.get()
    for team in teams[:4]:
        StageEntryFactory(stage=stage, team=team)
    data = _posted_by(host_client.get(_url(tournament)).content.decode(), league)
    assert data["s.SR.0.id"] == str(stage.pk)
    page = host_client.post(_url(tournament), {**data, "add_stage": "SR"}).content.decode()
    added = _posted_by(page, league)
    assert (added["s.SR.1.kind"], added["s.SR.1.size"]) == ("knockout", "2")
    assert "s.SR.1.third" not in added  # the Final alone, 1st v 2nd


def test_a_new_swiss_after_a_populated_stage_is_checked_against_its_entries(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest", order=1)
    teams = [TeamFactory(league=league, seed=i) for i in range(1, 17)]
    series.apply_series(
        league, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)], with_teams=False
    )
    stage = league.stages.get()
    for team in teams[:4]:
        StageEntryFactory(stage=stage, team=team)
    rows = [*series.rows_for(league), series.Row(name="Swiss 2", kind=series.SWISS, rounds=5)]
    with pytest.raises(series.SeriesError, match="4 teams admits at most 3 rounds"):
        series.apply_series(league, rows)


def test_no_js_add_stage_in_one_block_keeps_the_other_blocks_saved_rows(host_client, tournament):
    """RA-S3: each league block is its own form. "Add stage" in SR's form posts only SR's fields;
    SE's block must still show SE's saved stage, not a blank row."""
    wizard.enable(tournament)
    LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest", order=1)
    se = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry", order=2)
    series.apply_series(se, [series.Row(name="Swisszz", kind=series.SWISS, rounds=3)])
    html = host_client.post(
        _url(tournament),
        {"save_league": "SR", "add_stage": "SR", "s.SR.0.name": "A", "s.SR.0.kind": "swiss"},
    ).content.decode()
    assert 'value="Swisszz"' in html
