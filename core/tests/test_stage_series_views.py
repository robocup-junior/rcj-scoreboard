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


def _league(tournament, abbrev, order, **fields):
    return LeagueFactory(
        tournament=tournament, abbrev=abbrev, name=f"League {abbrev}", order=order, **fields
    )


def test_the_tick_copy_from_league_and_save_league(host_client, two_leagues):
    mine, other = two_leagues
    tournament = mine.tournament
    url = _url(tournament)
    rescue = _league(tournament, "RL", 12, league_type="rescue")
    html = host_client.get(url).content.decode()
    assert 'value="RL"' not in html  # a league of another type is not offered as a copy source
    # SE has a Final: its tick is shown (checked) and enabled; SR has no row with a knockout.
    assert 'name="s.SE.1.third" value="1" checked' in html
    assert 'name="s.SE.0.third" value="1" checked disabled' in html  # hidden and not posted
    assert 'name="s.SE.1.third_seen" value="1">' in html  # enabled: not "disabled"
    assert 'name="s.SE.0.third_seen" value="1" disabled' in html
    # The copy source is a single-choice pick list.
    assert "data-picklist" in html and 'type="radio" name="copy_source.SR" value="SE"' in html

    # Copy shows what it replaces first (amber without fixtures), then replaces.
    copying = _league(tournament, "CP", 10)
    series.apply_series(copying, [series.Row(name="Old", kind=series.SWISS, rounds=2)])
    page = host_client.post(url, {"copy_source.CP": "SE", "copy_preview": "CP"}).content.decode()
    assert "Replaces CP" in page and "1 stage: Old (2 rounds)." in page
    assert [s.name for s in copying.stages.all()] == ["Old"]  # nothing changed yet
    assert 'class="alert alert-warning" role="alert" data-copy-preview' in page
    # The previewed league stays checked.
    row = re.search(r'<input[^>]*name="copy_source.CP"[^>]*value="SE"[^>]*>', page).group(0)
    assert "checked" in row
    host_client.post(url, {"copy_source.CP": "SE", "copy_confirm": "CP"})
    assert [s.name for s in copying.stages.order_by("order")] == ["Swiss", "Final"]

    # The preview warns in red when fixtures exist.
    fixtures = _league(tournament, "FX", 11)
    for i in range(1, 5):
        TeamFactory(league=fixtures, seed=i)
    series.apply_series(fixtures, [series.Row(name="Swiss", kind=series.SWISS, rounds=2)])
    assert Match.objects.filter(stage__league=fixtures).exists()
    page = host_client.post(url, {"copy_source.FX": "SE", "copy_preview": "FX"}).content.decode()
    assert 'class="alert alert-danger" role="alert" data-copy-preview' in page
    assert "deleted with their stages" in page

    # A league of another type is not accepted as a source either.
    response = host_client.post(url, {"copy_source.FX": rescue.abbrev, "copy_confirm": "FX"})
    assert response.status_code == 302
    assert [s.name for s in fixtures.stages.all()] == ["Swiss"]

    # Save league only writes its own block.
    previous = list(other.stages.values_list("name", flat=True))
    response = host_client.post(
        url,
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

    # A refused save marks only that league's form unsaved: the wizard bar posts every form marked
    # unsaved on Continue, so a league with no stages (it shows a pre-filled "Swiss" row) must not be.
    blank = _league(tournament, "BL", 13)
    page = host_client.post(
        url,
        {"save_league": other.abbrev, f"s.{other.abbrev}.0.id": "", f"s.{other.abbrev}.0.name": ""},
    ).content.decode()
    assert "give the stage a name" in page
    forms = dict(re.findall(r'<form [^>]*id="series-form-(\d+)"([^>]*)>', page))
    assert "data-wizard-unsaved" in forms[str(other.pk)]
    assert "data-wizard-unsaved" not in forms[str(blank.pk)]
    assert not blank.stages.exists()


def test_stages_saved_since_the_page_was_loaded_are_not_overwritten(host_client, two_leagues):
    _mine, other = two_leagues
    url = _url(other.tournament)
    draft = _posted_by(host_client.get(url).content.decode(), other)
    stage = other.stages.get(name="Swiss")
    stage.name = "Renamed by another host"
    stage.save()
    # Add stage keeps the draft and the version it started from, so Save still sees the change.
    draft["s.SE.0.name"] = "Mine"
    added = host_client.post(url, {**draft, "add_stage": "SE"})
    assert added.status_code == 200
    draft = _posted_by(added.content.decode(), other)
    refused = host_client.post(url, draft)
    assert refused.status_code == 409
    shown = _posted_by(refused.content.decode(), other)
    assert (shown["s.SE.0.name"], shown["s.SE.token"]) == ("Mine", draft["s.SE.token"])
    # Neither does "Copy from league" replace stages the page did not show.
    third = _league(other.tournament, "TH", 3)
    series.apply_series(third, [series.Row(name="Third", kind=series.SWISS, rounds=2)])
    copy = {**draft, "copy_source.SE": "TH", "copy_confirm": "SE"}
    assert host_client.post(url, copy).status_code == 409
    names = other.stages.order_by("order").values_list("name", flat=True)
    assert list(names) == ["Renamed by another host", "Final"]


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


def test_the_form_is_marked_unsaved_only_when_the_host_changed_it(host_client, two_leagues):
    # SR has no stages: its untouched pre-filled "Swiss" row must not be saved by the wizard
    # bar's Continue, after "Show what it replaces" or after "Add stage" and then "Remove".
    mine, _ = two_leagues
    url = _url(mine.tournament)

    def marked(page):
        form = re.search(rf'<form [^>]*id="series-form-{mine.pk}"[^>]*>', page).group(0)
        return "data-wizard-unsaved" in form

    for typed in (False, True):
        data = _posted_by(host_client.get(url).content.decode(), mine)
        if typed:
            data["s.SR.0.name"] = "Opening"
        page = host_client.post(url, {**data, "copy_preview": "SR"}).content.decode()
        assert "data-copy-preview" in page
        assert marked(page) is typed, ("copy preview", typed)
        assert not mine.stages.exists()

        if typed:  # (the add-then-remove path is the same check once a row has been typed)
            continue
        added = host_client.post(url, {**data, "add_stage": "SR"}).content.decode()
        data = _posted_by(added, mine)
        page = host_client.post(url, {**data, "remove_row": "SR.1"}).content.decode()
        assert "s.SR.1.name" not in _posted_by(page, mine)
        assert marked(page) is typed, ("add then remove", typed)
        assert not mine.stages.exists()


def test_add_stage_follows_the_entries_of_a_populated_first_stage(host_client, tournament):
    # 8 league teams, but the saved Swiss plays with 4 entries: "Add stage" suggests the Final
    # (up to 5 teams), not the bracket of 4 for 8.
    wizard.enable(tournament)
    league = LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest", order=1)
    teams = [TeamFactory(league=league, seed=i) for i in range(1, 9)]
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
    # A new Swiss after the populated stage is checked against its entries.
    rows = [*series.rows_for(league), series.Row(name="Swiss 2", kind=series.SWISS, rounds=5)]
    with pytest.raises(series.SeriesError, match="4 teams admits at most 3 rounds"):
        series.apply_series(league, rows)

    # No-JS "Add stage" in one block keeps the other blocks' saved rows (RA-S3): each league
    # block is its own form, so SR's post carries only SR's fields.
    se = LeagueFactory(tournament=tournament, abbrev="SE", name="Soccer Entry", order=2)
    series.apply_series(se, [series.Row(name="Swisszz", kind=series.SWISS, rounds=3)])
    html = host_client.post(
        _url(tournament),
        {"save_league": "SR", "add_stage": "SR", "s.SR.0.name": "A", "s.SR.0.kind": "swiss"},
    ).content.decode()
    assert 'value="Swisszz"' in html
