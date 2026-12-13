"""Renaming a league renames its matches (E-03).

A league that is not in use yet may change its code; its match codes start with that code,
so they follow, and a bracket planned ahead is still filled by label when it is generated.
"""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, StageEntryFactory
from soccer.fixtures import generate_single_elim
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import make_soccer_stage
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _planned(league):
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, league=league, se_bracket_size=4, third_place_match=True
    )
    plan_single_elim(stage)
    return stage


def _rename(client, league, abbrev):
    url = reverse(
        "tournament:league_edit", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )
    data = {"league_type": "soccer", "name": league.name, "abbrev": abbrev}
    data |= {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}
    response = client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:2000]
    league.refresh_from_db()


def _rows(stage):
    return {m.pk: m for m in Match.objects.filter(stage=stage)}


def test_a_renamed_league_keeps_its_planned_bracket(host_client, league):
    stage = _planned(league)
    start = timezone.make_aware(datetime.datetime(2099, 4, 19, 10))
    with unlogged_writes("test setup: the planned rows get a time"):
        Match.objects.filter(stage=stage).update(scheduled_start=start)
    planned = _rows(stage)
    assert {m.code for m in planned.values()} == {
        f"IR#{stage.order}:{label}" for label in ("SF1", "SF2", "F", "3RD")
    }

    _rename(host_client, league, "NEW")  # the audit guard checks every renamed row is logged

    renamed = _rows(stage)
    prefix = f"NEW#{stage.order}:"
    assert {m.code for m in renamed.values()} == {
        prefix + label for label in ("SF1", "SF2", "F", "3RD")
    }
    final = next(m for m in renamed.values() if m.code == prefix + "F")
    assert (final.home_placeholder, final.away_placeholder) == (
        f"Winner of {prefix}SF1",
        f"Winner of {prefix}SF2",
    )
    third = next(m for m in renamed.values() if m.code == prefix + "3RD")
    assert third.home_placeholder == f"Runner-up of {prefix}SF1"

    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed)
    generate_single_elim(stage)

    # Generate fills the same rows, which keep their times: none dropped, none added.
    after = _rows(stage)
    assert set(after) == set(planned)
    assert all(m.scheduled_start == start for m in after.values())
    semis = [m for m in after.values() if m.code.endswith((":SF1", ":SF2"))]
    assert all(m.home_team_id and m.away_team_id for m in semis)


def test_a_rename_leaves_other_leagues_and_hand_typed_codes_alone(host_client, league):
    other = LeagueFactory(tournament=league.tournament, abbrev="IRX")
    theirs = _planned(other)
    ours = _planned(league)
    with unlogged_writes("test setup: a code typed by hand"):
        Match.objects.filter(stage=ours, code__endswith=":3RD").update(code="BRONZE")
    before = {m.pk: (m.code, m.home_placeholder) for m in Match.objects.filter(stage=theirs)}

    _rename(host_client, league, "XY")

    assert {
        m.pk: (m.code, m.home_placeholder) for m in Match.objects.filter(stage=theirs)
    } == before
    codes = set(Match.objects.filter(stage=ours).values_list("code", flat=True))
    assert codes == {f"XY#{ours.order}:SF1", f"XY#{ours.order}:SF2", f"XY#{ours.order}:F", "BRONZE"}


def test_a_rename_rewrites_the_published_placeholders(host_client, league):
    stage = _planned(league)
    final = Match.objects.get(stage=stage, code__endswith=":F")
    snapshot = {
        "home_placeholder": final.home_placeholder,
        "away_placeholder": "Seed 1",
        "round": 2,
    }
    with unlogged_writes("test setup: the final as published"):
        Match.objects.filter(pk=final.pk).update(published_snapshot=snapshot)

    _rename(host_client, league, "NEW")

    final.refresh_from_db()
    assert final.published_snapshot == {
        "home_placeholder": f"Winner of NEW#{stage.order}:SF1",
        "away_placeholder": "Seed 1",
        "round": 2,
    }


def test_the_edit_form_warns_in_red_that_the_matches_are_renamed(host_client, league):
    url = reverse("tournament:league_edit", kwargs={"slug": league.tournament.slug, "abbrev": "IR"})
    assert "data-rename-warning" not in host_client.get(url).content.decode()  # no matches yet

    stage = _planned(league)
    page = host_client.get(url).content.decode()
    warning = page[page.index("data-rename-warning") :]
    warning = warning[: warning.index("</div>")]
    assert 'class="alert alert-danger mb-0" role="alert"' in page
    assert "renames this league's 4 matches" in warning
    assert f"IR#{stage.order}:SF1 becomes NEW#{stage.order}:SF1" in warning

    # A league in use keeps its code (B060), so there is nothing to warn about.
    StageEntryFactory(stage=stage, seed=1)
    assert "data-rename-warning" not in host_client.get(url).content.decode()
