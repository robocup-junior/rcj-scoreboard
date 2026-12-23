"""Renaming a league renames its matches (E-03).

A league that is not in use yet may change its code; its match codes start with that code,
so they follow, and a bracket planned ahead is still filled by label when it is generated.
"""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.activity.page import ActivityFilter, activity_queryset
from core.forms.league import LeagueForm
from core.models import League
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory
from rescue.tests.factories import RescueRunFactory
from soccer.fixtures import generate_single_elim
from soccer.fixtures.single_elim import plan_single_elim
from soccer.match_codes import rename_league
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.facets import facet
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

# A hand-typed code that merely contains the league code after a placeholder lead.
HAND_TYPED = "Winner of IR#9:X"


def _planned(league):
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, league=league, se_bracket_size=4, third_place_match=True
    )
    plan_single_elim(stage)
    return stage


def _edit_url(league):
    return reverse(
        "tournament:league_edit", kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev}
    )


def _data(league, abbrev):
    data = {"league_type": "soccer", "name": league.name, "abbrev": abbrev}
    return data | {"points_win": 3, "points_draw": 1, "points_loss": 0, "bye_home_goals": 10}


def _rows(stage):
    return {m.pk: m for m in Match.objects.filter(stage=stage)}


def _codes(stage):
    return {m.pk: m.code for m in Match.objects.filter(stage=stage)}


def facet_a_renamed_league_keeps_its_planned_bracket(host_client, league):
    stage = _planned(league)
    start = timezone.make_aware(datetime.datetime(2099, 4, 19, 10))
    with unlogged_writes("test setup: the planned rows get a time"):
        Match.objects.filter(stage=stage).update(scheduled_start=start)
    planned = _rows(stage)
    assert {m.code for m in planned.values()} == {
        f"IR#{stage.order}:{label}" for label in ("SF1", "SF2", "F", "3RD")
    }

    # The audit guard checks every renamed row is logged.
    response = host_client.post(_edit_url(league), _data(league, "NEW"))
    assert response.status_code == 302, response.content.decode()[:2000]

    for seed in range(1, 5):
        StageEntryFactory(stage=stage, seed=seed)
    generate_single_elim(stage)

    # Generate fills the same rows, which keep their times: none dropped, none added.
    after = _rows(stage)
    assert set(after) == set(planned)
    assert all(m.scheduled_start == start for m in after.values())
    semis = [m for m in after.values() if m.code.endswith((":SF1", ":SF2"))]
    assert all(m.home_team_id and m.away_team_id for m in semis)


def facet_a_rename_rewrites_the_league_codes_and_placeholders_only(league):
    other = LeagueFactory(tournament=league.tournament, abbrev="IRX")
    theirs = _planned(other)
    ours = _planned(league)
    with unlogged_writes("test setup: a code typed by hand"):
        Match.objects.filter(stage=ours, code__endswith=":3RD").update(code=HAND_TYPED)
    before = {m.pk: (m.code, m.home_placeholder) for m in Match.objects.filter(stage=theirs)}
    versions = dict(Match.objects.filter(stage=ours).values_list("pk", "version"))

    league.abbrev = "XY"
    rename_league(league, "IR")

    # Open edit pages of these matches go stale, as after any save.
    assert dict(Match.objects.filter(stage=ours).values_list("pk", "version")) == {
        pk: version + 1 for pk, version in versions.items()
    }

    assert {
        m.pk: (m.code, m.home_placeholder) for m in Match.objects.filter(stage=theirs)
    } == before
    codes = set(_codes(ours).values())
    assert codes == {
        f"XY#{ours.order}:SF1",
        f"XY#{ours.order}:SF2",
        f"XY#{ours.order}:F",
        HAND_TYPED,
    }
    final = Match.objects.get(stage=ours, code=f"XY#{ours.order}:F")
    assert (final.home_placeholder, final.away_placeholder) == (
        f"Winner of XY#{ours.order}:SF1",
        f"Winner of XY#{ours.order}:SF2",
    )
    bronze = Match.objects.get(stage=ours, code=HAND_TYPED)
    assert bronze.home_placeholder == f"Runner-up of XY#{ours.order}:SF1"


def facet_activity_finds_a_rename_by_the_new_code(league):
    stage = _planned(league)
    final = Match.objects.get(stage=stage, code__endswith=":F")

    league.abbrev = "NEW"
    rename_league(league, "IR")

    final.refresh_from_db()
    entry = activity_queryset(league.tournament, ActivityFilter(match=final.code)).first()
    assert entry.object_pk == str(final.pk)
    assert entry.object_repr == final.code
    assert entry.changes["code"] == [f"IR#{stage.order}:F", final.code]


def facet_a_rename_rewrites_the_published_placeholders(league):
    stage = _planned(league)
    final = Match.objects.get(stage=stage, code__endswith=":F")
    snapshot = {
        "home_placeholder": final.home_placeholder,
        "away_placeholder": "Seed 1",
        "round": 2,
    }
    with unlogged_writes("test setup: the final as published"):
        Match.objects.filter(pk=final.pk).update(published_snapshot=snapshot)

    league.abbrev = "NEW"
    rename_league(league, "IR")

    final.refresh_from_db()
    assert final.published_snapshot == {
        "home_placeholder": f"Winner of NEW#{stage.order}:SF1",
        "away_placeholder": "Seed 1",
        "round": 2,
    }


def facet_two_edits_opened_together_leave_the_matches_on_the_last_code(league):
    stage = _planned(league)
    forms = [
        LeagueForm(
            _data(league, code),
            instance=League.objects.get(pk=league.pk),
            tournament=league.tournament,
        )
        for code in ("NEW", "XY")
    ]
    assert all(form.is_valid() for form in forms), [form.errors for form in forms]

    for form in forms:
        form.save()

    league.refresh_from_db()
    assert league.abbrev == "XY"
    assert all(code.startswith(f"XY#{stage.order}:") for code in _codes(stage).values())


def facet_a_code_the_matches_cannot_take_is_refused(host_client, league):
    other = LeagueFactory(tournament=league.tournament, abbrev="OLD")
    theirs = _planned(other)
    ours = _planned(league)
    with unlogged_writes("test setup: a match code left behind by an earlier rename"):
        Match.objects.filter(stage=theirs, code__endswith=":SF1").update(
            code=f"NEW#{ours.order}:SF1"
        )
    before = _codes(ours)

    response = host_client.post(_edit_url(league), _data(league, "NEW"))

    assert response.status_code == 400  # the form again, with the error
    assert f"NEW#{ours.order}:SF1" in str(response.context["form"].errors["abbrev"])
    league.refresh_from_db()
    assert league.abbrev == "IR"
    assert _codes(ours) == before


def _admin_post(admin_client, league, abbrev, **fields):
    data = _data(league, abbrev) | {"tournament": league.tournament.pk, "order": league.order}
    return admin_client.post(
        reverse("admin:core_league_change", args=[league.pk]),
        data | fields | {"_save": "Save"},
    )


def facet_a_rename_in_the_admin_renames_the_matches_too(admin_client, league):
    stage = _planned(league)

    response = _admin_post(admin_client, league, "NEW")

    assert response.status_code == 302, response.content.decode()[:2000]
    league.refresh_from_db()
    assert league.abbrev == "NEW"
    assert all(code.startswith(f"NEW#{stage.order}:") for code in _codes(stage).values())
    final = Match.objects.get(stage=stage, code=f"NEW#{stage.order}:F")
    assert final.home_placeholder == f"Winner of NEW#{stage.order}:SF1"


def facet_a_rename_leaves_results_of_an_earlier_scoring_alone(admin_client, league):
    stage, _ = make_soccer_stage(STAGE_TYPE_ROUND_ROBIN, league=league)
    forfeit = report_match(
        MatchFactory(stage=stage),
        3,
        0,
        status=Match.Status.FORFEITED,
        home_points=3,
        away_points=0,
    )

    # A forfeit gives points_win, so 3:0 no longer passes the match's own checks at 5.
    response = _admin_post(admin_client, league, "NEW", points_win=5)

    assert response.status_code == 302, response.content.decode()[:2000]
    forfeit.refresh_from_db()
    assert forfeit.code.startswith("NEW#")
    assert (forfeit.home_points, forfeit.away_points) == (3, 0)


def facet_the_admin_refuses_a_code_the_matches_cannot_take(admin_client, league):
    other = LeagueFactory(tournament=league.tournament, abbrev="OLD")
    theirs = _planned(other)
    ours = _planned(league)
    with unlogged_writes("test setup: a match code left behind by an earlier rename"):
        Match.objects.filter(stage=theirs, code__endswith=":SF1").update(
            code=f"NEW#{ours.order}:SF1"
        )
    before = _codes(ours)

    response = _admin_post(admin_client, league, "NEW")

    assert response.status_code == 302
    page = admin_client.get(response.url).content.decode()
    assert f"NEW#{ours.order}:SF1" in page
    league.refresh_from_db()
    assert league.abbrev == "IR"
    assert _codes(ours) == before


def facet_the_admin_refuses_a_code_a_rescue_run_holds(admin_client, league):
    stage, _ = make_soccer_stage(STAGE_TYPE_ROUND_ROBIN, league=league)
    match = MatchFactory(stage=stage, sequence=1)
    rescue = LeagueFactory(tournament=league.tournament, abbrev="NEW", league_type="rescue")
    run = RescueRunFactory(
        stage=StageFactory(league=rescue, order=stage.order, league_app="rescue", stage_type="line")
    )
    # An earlier rename of the Rescue league: its run keeps the code it was printed with.
    rescue.abbrev = "OLD"
    rescue.save()

    response = _admin_post(admin_client, league, "NEW")

    assert response.status_code == 302
    assert (
        f"{run.code}, a code another match or Rescue run"
        in admin_client.get(response.url).content.decode()
    )
    league.refresh_from_db()
    match.refresh_from_db()
    assert (league.abbrev, match.code) == ("IR", f"IR#{stage.order}:01")


def facet_the_edit_form_counts_the_matches_a_new_code_renames(league):
    def preview(**kwargs):
        form = LeagueForm(instance=league, tournament=league.tournament, **kwargs)
        return form.renamed_matches, form.rename_example

    assert preview() == (0, None)  # no matches yet
    stage = _planned(league)
    assert preview() == (4, (f"IR#{stage.order}:SF1", f"NEW#{stage.order}:SF1"))
    # A league in use keeps its code (B060), so there is nothing to warn about.
    assert preview(in_use="In use: 1 team.") == (0, None)


@pytest.mark.django_db
def test_scenarios(request, league):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, league) as get:  # a_renamed_league_keeps_its_planned_bracket
        facet_a_renamed_league_keeps_its_planned_bracket(
            host_client=get("host_client"), league=league
        )
    with facet(request, league) as get:  # a_rename_rewrites_the_league_codes_and_placeholders_only
        facet_a_rename_rewrites_the_league_codes_and_placeholders_only(league=league)
    with facet(request, league) as get:  # activity_finds_a_rename_by_the_new_code
        facet_activity_finds_a_rename_by_the_new_code(league=league)
    with facet(request, league) as get:  # a_rename_rewrites_the_published_placeholders
        facet_a_rename_rewrites_the_published_placeholders(league=league)
    with facet(
        request, league
    ) as get:  # two_edits_opened_together_leave_the_matches_on_the_last_code
        facet_two_edits_opened_together_leave_the_matches_on_the_last_code(league=league)
    with facet(request, league) as get:  # a_code_the_matches_cannot_take_is_refused
        facet_a_code_the_matches_cannot_take_is_refused(
            host_client=get("host_client"), league=league
        )
    with facet(request, league) as get:  # a_rename_in_the_admin_renames_the_matches_too
        facet_a_rename_in_the_admin_renames_the_matches_too(
            admin_client=get("admin_client"), league=league
        )
    with facet(request, league) as get:  # a_rename_leaves_results_of_an_earlier_scoring_alone
        facet_a_rename_leaves_results_of_an_earlier_scoring_alone(
            admin_client=get("admin_client"), league=league
        )
    with facet(request, league) as get:  # the_admin_refuses_a_code_the_matches_cannot_take
        facet_the_admin_refuses_a_code_the_matches_cannot_take(
            admin_client=get("admin_client"), league=league
        )
    with facet(request, league) as get:  # the_admin_refuses_a_code_a_rescue_run_holds
        facet_the_admin_refuses_a_code_a_rescue_run_holds(
            admin_client=get("admin_client"), league=league
        )
    with facet(request, league) as get:  # the_edit_form_counts_the_matches_a_new_code_renames
        facet_the_edit_form_counts_the_matches_a_new_code_renames(league=league)
