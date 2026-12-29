"""Setup wizard part 2a: Fields and tables, Teams, Participants, Stages, and the follow-ups
(Skip asks when there are unsaved changes; the to-dos are coherent)."""

import pytest
from django.urls import reverse

from core.setup import setup_templates, wizard
from core.setup.apply_template import apply_template
from core.tests.factories import LeagueFactory, TeamFactory

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


# -- Fields, Teams and Participants -----------------------------------------------------------


# -- Stages -------------------------------------------------------------------------------------


def _row(abbrev, i, **fields):
    return {f"s.{abbrev}.{i}.{k}": v for k, v in fields.items()}


def test_a_series_is_checked_saved_and_edited_not_repeated(host_client, started):
    """Slow: saves series that generate fixtures for four teams."""

    league = LeagueFactory(tournament=started, abbrev="SV")
    # A series that does not fit shows the problem and saves nothing.
    data = {
        **_row("SV", 0, name="Swiss", kind="swiss"),
        **_row("SV", 1, name="Places", kind="round_robin", intake="group_top", n="2"),
    }
    response = host_client.post(_url("stage_series", started), data)
    assert response.status_code == 200 and "group phase just before" in response.content.decode()
    assert not league.stages.exists()
    # S04: a knockout takes its size tier by tier; another receiving stage keeps "best N / top
    # K" and its count after Save (W-13).
    data = {
        **_row("SV", 0, name="Swiss", kind="swiss", rounds="4"),
        **_row("SV", 1, name="Places", kind="round_robin", intake="best_n", n="6"),
        **_row("SV", 2, name="Finals", kind="knockout", size="4", intake="best_n", n="4"),
    }
    assert host_client.post(_url("stage_series", started), data).status_code == 302
    assert league.stages.count() == 3
    html = host_client.get(_url("stage_series", started)).content.decode()
    _first, places, finals = html.split("data-stage-row")[1:4]  # the page's script names it too
    assert "data-intake>" in places and 'data-for="knockout" hidden>' in places
    assert 'name="s.SV.1.n" type="number" min="1" value="6"' in places
    assert "data-intake hidden>" in finals and 'data-for="knockout">' in finals
    assert 'name="s.SV.2.n" type="number" min="1" value=""' in finals

    # Saving creates the stages and the fixtures; saving the same page again edits, never repeats.
    other = LeagueFactory(tournament=started, abbrev="S2")
    for i in range(1, 5):
        TeamFactory(league=other, seed=i)
    data = {
        **_row("S2", 0, name="Groups", kind="group", groups="2", legs="1"),
        **_row("S2", 1, name="Finals", kind="knockout", size="4", intake="group_top", n="2"),
    }
    response = host_client.post(_url("stage_series", started), data)
    assert response.status_code == 302
    first, finals = other.stages.order_by("order")
    assert first.matches.count() == 2  # 2 teams per group: one match each
    assert finals.soccer_config.takes_to_place == 4
    again = {
        **_row("S2", 0, id=first.pk, name="Group stage", kind="group", groups="2", legs="1"),
        **_row(
            "S2",
            1,
            id=finals.pk,
            name="Finals",
            kind="knockout",
            size="4",
            intake="group_top",
            n="2",
        ),
    }
    host_client.post(_url("stage_series", started), again)
    assert other.stages.count() == 2 and other.stages.get(order=1).name == "Group stage"


# -- the follow-ups -----------------------------------------------------------------------------
