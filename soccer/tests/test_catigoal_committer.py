"""Committing CatiGoal plans: first import, re-import sync and the refusal rules."""

import re

import pytest

from core.models import (
    Field,
    League,
    Stage,
    Tournament,
    TournamentMembership,
)
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    UserFactory,
)
from rescue.models import RescueRun
from rescue.tests.factories import RescueRunFactory
from soccer.catigoal.committer import ImportConflict, commit_plan
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.presenter import plan_to_context
from soccer.catigoal.snapshot import load_snapshot
from soccer.models import (
    Match,
)
from soccer.tests.catigoal_committer_helpers import REPUBLISHED, _republish
from soccer.tests.catigoal_committer_helpers import _import as _import
from soccer.tests.catigoal_fixtures import feed
from tests.audit_guard import unlogged_writes
from tests.world import module_world

pytestmark = pytest.mark.django_db

#: A second round-robin group of the trimmed RCJE26 feed (it keeps one row per stage).
GROUP_2_MATCH = (134,)
FEED_KEEP = {"RCJE26": GROUP_2_MATCH, "RCJI25": ()}


def _reimport(actor, slug="RCJE26", *, edit_matches=None, edit_leagues=None, **params):
    """Plan the trimmed ``slug`` feed (optionally edited) against the DB and commit it."""
    fixture = feed(slug, keep=FEED_KEEP[slug], edit_matches=edit_matches, edit_leagues=edit_leagues)
    return _import(actor, slug, fixture, **params)


def _ghost_on_first_bye(payload):
    row = next(r for r in payload["matches"] if r.get("team1") and not r.get("team2"))
    row["referees"] = [{"first_name": "Ghost", "last_name": "Ref"}]


def _build_rcje26():
    actor = UserFactory()
    _reimport(actor)
    return actor


def _build_rcji25():
    actor = UserFactory()
    _import(actor, "RCJI25", feed("RCJI25", edit_matches=_ghost_on_first_bye))
    return actor


#: The importing user; the trimmed RCJE26 / RCJI25 feeds are imported once per module.
rcje26 = module_world(_build_rcje26)
rcji25 = module_world(_build_rcji25)


def _add_stage(abbrev, name, position=None):
    def edit(payload):
        stages = next(lg for lg in payload["leagues"] if lg["abbrev"] == abbrev)["league_stages"]
        stage = {"name": name, "standings_publishing_state": "UNPUBLISHED"}
        stages.insert(len(stages) if position is None else position, stage)

    return edit


def _match(slug, sequence):
    return Match.objects.get(stage__league__tournament__slug=slug, sequence=sequence)


class TestStageResync:
    """Existing stages keep their order (match codes embed it) across feed restructures."""

    def test_local_stage_on_the_planned_order_is_kept(self, rcje26):
        league = League.objects.get(abbrev="1V1ST")
        Stage.objects.create(
            league=league,
            name="Local Playoffs",
            order=4,
            league_app="soccer",
            stage_type="single_elim",
        )
        _reimport(rcje26, edit_leagues=_add_stage("1v1St", "Grand Final"))
        assert dict(Stage.objects.filter(league=league).values_list("name", "order")) == {
            "Round Robin": 1,
            "Semifinals": 2,
            "Finals": 3,
            "Local Playoffs": 4,
            "Grand Final": 5,
        }

    def test_match_moved_to_a_new_stage_is_left_in_place(self, rcje26):
        n_matches = Match.objects.count()
        moved = []

        def move_one_final(payload):
            row = next(
                r
                for r in payload["matches"]
                if (r["league"], r["league_stage"]) == ("1vs1 Entry League", "Finals")
            )
            row.update(league_stage="Grand Finale", last_published=REPUBLISHED)
            moved.append(row["number"])

        _reimport(
            rcje26, edit_matches=move_one_final, edit_leagues=_add_stage("1v1St", "Grand Finale")
        )
        assert Match.objects.count() == n_matches
        match = Match.objects.get(
            stage__league__abbrev="1V1ST", external_ref__catigoal__number=moved[0]
        )
        assert match.stage.name == "Finals"


class TestTournamentIdentity:
    def test_refuses_to_reimport_into_an_archived_tournament(self, rcje26):
        t = Tournament.objects.get(slug="rcje26")
        seats = TournamentMembership.objects.filter(tournament=t)
        assert list(seats.values_list("user", "role")) == [
            (rcje26.pk, TournamentMembership.Role.HOST)
        ], "a non-superuser importer gets a host seat"
        t.is_archived = True
        t.save()
        before = Match.objects.filter(stage__league__tournament=t).count()
        with pytest.raises(ImportConflict, match="archived"):
            _reimport(rcje26, import_scores=True)
        assert Match.objects.filter(stage__league__tournament=t).count() == before
        assert not Match.objects.filter(
            stage__league__tournament=t, status=Match.Status.COMPLETED
        ).exists()


def test_reimport_refuses_a_stage_that_is_not_soccer(rcje26):
    with unlogged_writes("test data: a Rescue stage under a CatiGoal league"):
        Stage.objects.filter(league__abbrev="1V1ST").update(league_app="rescue")
    with pytest.raises(ImportConflict, match="not a soccer stage"):
        _reimport(rcje26)


def test_reimport_refuses_a_non_soccer_league_with_the_same_abbrev(rcje26):
    with unlogged_writes("test data: a non-soccer league"):
        League.objects.filter(abbrev="1V1ST").update(
            league_type=League.Type.RESCUE, points_win=None, points_draw=None, points_loss=None
        )
    with pytest.raises(ImportConflict):
        _reimport(rcje26)
    league = League.objects.get(abbrev="1V1ST")
    assert league.league_type == League.Type.RESCUE
    assert league.points_win is None


def test_reimport_refuses_a_match_code_a_rescue_run_holds(rcje26):
    t = Tournament.objects.get(slug="rcje26")
    gone = Match.objects.filter(stage__league__tournament=t, is_bye=False).order_by("pk").first()
    rescue = LeagueFactory(tournament=t, league_type=League.Type.RESCUE)
    run = RescueRunFactory(
        stage=StageFactory(league=rescue, league_app="rescue", stage_type="line")
    )
    with unlogged_writes("test data: a match deleted here, a run printed under its code"):
        Match.objects.filter(pk=gone.pk).delete()
        RescueRun.objects.filter(pk=run.pk).update(code=gone.code)

    with pytest.raises(ImportConflict, match=re.escape(f"{gone.code!r} is held by a Rescue run")):
        _reimport(rcje26)
    assert not Match.objects.filter(tournament=t, code=gone.code).exists()


def test_reimport_stops_when_a_pitch_name_belongs_to_another_location_group(rcje26):
    pitch = Field.objects.filter(tournament__slug="rcje26").order_by("pk").first()
    for group in ("rescue", "room"):
        with unlogged_writes("test data: the pitch becomes another kind of location"):
            Field.objects.filter(pk=pitch.pk).update(group=group)

        with pytest.raises(ImportConflict, match=re.escape(pitch.name)):
            _reimport(rcje26)

        pitch.refresh_from_db()
        assert pitch.group == group
        assert not Field.objects.filter(tournament__slug="rcje26", name=pitch.name, group="soccer")


class TestFieldLeagues:
    """A match only lands on a field ``Field.usable_by`` lets its league use."""

    PITCH = "Field 5 (1vs1 Standard Kit)"

    def _restrict_pitch_away_from_match_1(self):
        """Pin the pitch to a league other than match 1's."""
        match = _match("rcje26", 1)
        other = League.objects.filter(tournament=match.stage.league.tournament).exclude(
            pk=match.stage.league_id
        )[0]
        Field.objects.get(name=self.PITCH).leagues.set([other])
        return match

    def test_plan_reports_the_field_and_leaves_it_unset(self, rcje26):
        actor = rcje26
        match = self._restrict_pitch_away_from_match_1()
        before = match.field_id
        params = ImportParams(region_slug="germany", slug="RCJE26", default_country="BR")
        fixture = feed("RCJE26", keep=GROUP_2_MATCH, edit_matches=_republish(1, pitch=self.PITCH))
        plan = build_plan(fixture, params, load_snapshot("RCJE26"))

        refused = [w.message for w in plan.warnings if w.kind == "field_not_usable"]
        assert len(refused) == 1 and "Match 1 " in refused[0] and self.PITCH in refused[0]
        assert next(m for m in plan.matches if m.sequence == 1).field_name is None
        sections = {label: kinds for _, label, kinds in plan_to_context(plan)["warning_sections"]}
        assert "field_not_usable" in {
            k["kind"] for k in sections["Needs your attention before importing"]
        }

        result = commit_plan(plan, params, actor=actor)
        match.refresh_from_db()
        assert match.field_id is None and before is not None
        assert result.warnings == []  # the plan already reported it
