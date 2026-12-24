"""Committing CatiGoal plans: first import, re-import sync and the refusal rules."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from core.models import (
    Field,
    League,
    PersonAvailability,
    Stage,
    StageEntry,
    Team,
    Tournament,
    TournamentMembership,
)
from core.people.models import Person, RoleAssignment
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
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
    FINAL_THIRD_SIZE,
    KNOCKOUT_FINAL_THIRD,
    Match,
    MatchReferee,
    Referee,
    RefereeLeagueEligibility,
)
from soccer.referees.assignments import set_pinned
from soccer.results import standings
from soccer.tests.catigoal_committer_helpers import REPUBLISHED, _republish
from soccer.tests.catigoal_committer_helpers import _import as _import
from soccer.tests.catigoal_fixtures import feed
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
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


def _officials(match):
    return {
        (mr.referee.person.first_name, mr.referee.person.last_name): mr.role
        for mr in MatchReferee.objects.filter(match=match)
    }


def _match(slug, sequence):
    return Match.objects.get(stage__league__tournament__slug=slug, sequence=sequence)


@pytest.mark.sweep  # a whole feed is hundreds of rows (~7 s); the trimmed feeds cover the rules
@pytest.mark.parametrize(
    "slug, leagues, stages, teams, matches, referees",
    [("RCJE2025", 8, 9, 47, 146, 19)],
)
def test_first_import_of_a_full_feed_creates_the_graph(
    db, slug, leagues, stages, teams, matches, referees
):
    """Smoke: the one full-size import."""
    result = _import(UserFactory(), slug, feed(slug, full=True))
    t = Tournament.objects.get(slug=slug.lower())
    assert t.external_ref["catigoal"]["slug"] == slug
    assert League.objects.filter(tournament=t).count() == leagues
    assert Stage.objects.filter(league__tournament=t).count() == stages
    assert Team.objects.filter(league__tournament=t).count() == teams
    assert Match.objects.filter(stage__league__tournament=t).count() == matches
    assert Referee.objects.filter(tournament=t).count() == referees
    assert (result.created["matches"], result.updated["matches"]) == (matches, 0)
    assert not Match.objects.filter(code="").exists()


@pytest.mark.sweep
def test_imported_stages_are_first_class_soccer_stages(rcji25):
    stages = Stage.objects.filter(league__tournament__slug="rcji25")
    assert all(hasattr(s, "soccer_config") for s in stages)
    swiss = stages.get(league__abbrev="OPEN", stage_type="swiss")
    assert swiss.soccer_config.swiss_rounds == 7
    assert stages.filter(stage_type="round_robin").first().soccer_config.rr_legs == 1
    assert stages.filter(stage_type="single_elim").first().soccer_config.se_bracket_size == 2
    assert Match.objects.filter(stage=swiss, is_bye=False).first().stage_round is not None
    bye = Match.objects.filter(is_bye=True).first()
    assert (bye.status, bye.home_goals, bye.away_goals) == ("completed", 10, 0)
    assert bye.code
    assert not _officials(bye), "a bye never gets officials"

    params = ImportParams(region_slug="germany", slug="RCJI25", default_country="BR")
    plan = build_plan(feed("RCJI25"), params, load_snapshot("RCJI25"))
    for planned in plan.stages:
        if planned.stage_type == "swiss":
            planned.swiss_rounds = 9
    commit_plan(plan, params, actor=rcji25)
    swiss.soccer_config.refresh_from_db()
    assert swiss.soccer_config.swiss_rounds == 9, "the feed has more rounds"

    # The format is the host's: a refresh of the feed's 7 rounds and plain finals keeps it.
    finals = _match("rcji25", 94).stage.soccer_config
    finals.knockout_format, finals.se_bracket_size = KNOCKOUT_FINAL_THIRD, FINAL_THIRD_SIZE
    finals.save()
    _import(rcji25, "RCJI25", feed("RCJI25"))
    swiss.soccer_config.refresh_from_db()
    finals.refresh_from_db()
    assert swiss.soccer_config.swiss_rounds == 9
    assert finals.se_bracket_size == FINAL_THIRD_SIZE
    assert _match("rcji25", 94).code == "OPEN#3:F", "the feed says which match is the final"


def _versions(slug="rcje26"):
    return dict(
        Match.objects.filter(stage__league__tournament__slug=slug).values_list("pk", "version")
    )


def _republish_all(payload):
    for row in payload["matches"]:
        row["last_published"] = REPUBLISHED


def _swap_teams(number, stamp):
    """Re-publish feed row ``number`` with home and away swapped (an FK-only edit)."""

    def edit(payload):
        row = next(r for r in payload["matches"] if r["number"] == number)
        row.update(team1=row["team2"], team2=row["team1"], last_published=stamp)

    return edit


@pytest.mark.sweep
def test_reimport_syncs_republished_fixtures(rcje26):
    """One import then a chain of re-imports on one world (each costs a plan and a commit)."""
    actor = rcje26
    group_phase = Stage.objects.get(league__abbrev="2V2IR", name="Group Phase")
    entries = StageEntry.objects.filter(stage=group_phase)
    assert set(entries.values_list("group", flat=True)) == {1, 2}
    knockout = Stage.objects.filter(stage_type="single_elim").first()
    assert set(StageEntry.objects.filter(stage=knockout).values_list("group", flat=True)) <= {None}
    matches, officials = len(_versions()), MatchReferee.objects.count()
    result = _reimport(actor)
    assert (result.updated["matches"], result.skipped["matches"]) == (0, matches)
    assert result.created["matches"] == 0
    assert (len(_versions()), MatchReferee.objects.count()) == (matches, officials)

    match = _match("rcje26", 1)
    snapshot = match.published_snapshot
    assert snapshot is not None and match.publish_state == "published"
    assert snapshot["duration"] is not None  # fixed at creation

    def sync(edit):
        before = _versions()
        result = _reimport(actor, edit_matches=edit)
        assert result.updated["matches"] == 1
        match = _match("rcje26", 1)
        assert _versions() == {**before, match.pk: before[match.pk] + 1}, "version bumps by one"
        return match

    match = sync(_republish(1, "2099-01-02T10:00:00", start="2099-01-01T09:00:00"))
    assert match.scheduled_start.year == 2099, "scalar"
    # P-5: an import updates the working values; the match reads published with changes.
    assert match.published_snapshot == snapshot and match.publish_state == "changed"
    swap = _swap_teams(1, "2099-01-03T10:00:00")
    pitch = _republish(1, "2099-01-03T10:00:00", pitch="Field 5 (1vs1 Standard Kit)")
    match = sync(lambda payload: (swap(payload), pitch(payload)))  # an FK-only and a field edit
    assert match.field.name == "Field 5 (1vs1 Standard Kit)", "field"
    assert match.home_team.name == "Team 080", "teams"

    # V8-8: the import writes the columns it changed, not the whole row, so a publish or
    # unpublish that lands while it commits is not undone.
    real_save = Match.save

    def save_after_a_concurrent_unpublish(self, *args, **kwargs):
        with unlogged_writes("test: a concurrent unpublish"):
            Match.objects.filter(pk=self.pk).update(visibility="internal", published_snapshot=None)
        return real_save(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Match, "save", save_after_a_concurrent_unpublish)
        _reimport(
            actor, edit_matches=_republish(1, "2099-01-05T10:00:00", start="2098-01-01T09:00:00")
        )
    match.refresh_from_db()
    assert match.scheduled_start.year == 2098
    assert match.visibility == "internal" and match.published_snapshot is None


@pytest.mark.sweep
def test_played_here_rows_keep_their_version_and_scores_fill_the_rest(rcje26):
    actor = rcje26
    played_here = _match("rcje26", 1)
    played_here.status = Match.Status.COMPLETED
    played_here.home_goals, played_here.away_goals = 7, 1
    played_here.reported_by, played_here.reported_at = actor, timezone.now()
    played_here.save()
    version = played_here.version

    result = _reimport(actor, edit_matches=_republish(1, start="2099-01-01T09:00:00"))
    assert result.updated["matches"] == 0
    played_here.refresh_from_db()
    assert played_here.version == version
    assert played_here.external_ref["catigoal"]["last_published"] == REPUBLISHED
    assert played_here.scheduled_start.year != 2099

    result = _reimport(actor, import_scores=True)
    assert result.updated["matches"] >= 1
    played_here.refresh_from_db()
    assert (played_here.home_goals, played_here.away_goals) == (7, 1)
    fixture = _match("rcje26", 46)
    assert fixture.status == Match.Status.COMPLETED
    assert fixture.home_points is not None and fixture.away_points is not None
    assert (fixture.reported_by, fixture.reported_at is not None) == (actor, True)
    stage = Stage.objects.filter(stage_type="round_robin", matches__status="completed").first()
    rows = standings.compute(stage)
    assert any(r.played > 0 for r in rows) and any(r.points > 0 for r in rows)

    # A re-published but otherwise identical feed must not 409 a referee app.
    before = _versions()
    result = _reimport(actor, edit_matches=_republish_all, import_scores=True)
    assert (result.updated["matches"], result.skipped["matches"]) == (0, len(before))
    assert _versions() == before
    # The bookkeeping still lands, so the next refresh plans these rows as SKIP.
    stamps = Match.objects.filter(stage__league__tournament__slug="rcje26")
    assert set(stamps.values_list("external_ref__catigoal__last_published", flat=True)) == {
        REPUBLISHED
    }


@pytest.mark.sweep
def test_officials_are_bound_matched_and_never_duplicated(rcji25):
    actor = rcji25
    assert _officials(_match("rcji25", 1)) == {
        ("Referee", "062"): MatchReferee.Role.MAIN,
        ("Referee", "057"): MatchReferee.Role.ASSISTANT,
        ("Referee", "059"): MatchReferee.Role.ASSISTANT,
    }
    # CatiGoal is authoritative: bound although no local eligibility rows exist.
    assert not PersonAvailability.objects.exists()
    assert not RefereeLeagueEligibility.objects.exists()

    before = _versions("rcji25")
    officials = [{"first_name": "Referee", "last_name": "057"}]
    result = _reimport(
        actor, "RCJI25", edit_matches=_republish(1, "2099-01-02T10:00:00", referees=officials)
    )
    assert (result.updated["matches"], result.skipped["matches"]) == (1, len(before) - 1)
    assert _officials(_match("rcji25", 1)) == {("Referee", "057"): MatchReferee.Role.MAIN}
    assert _versions("rcji25") == before, "a referee-only republish does not bump the version"

    referee = Referee.objects.get(person__first_name="Referee", person__last_name="057")
    referee.person.first_name = "Referee "  # stored untrimmed
    referee.person.save(update_fields=["first_name"])
    officials = [
        {"first_name": " referee ", "last_name": "057"},
        {"first_name": "Nora", "last_name": "Newby"},
    ]
    for stamp in ("2099-01-03T10:00:00", "2099-01-04T10:00:00"):
        _reimport(actor, "RCJI25", edit_matches=_republish(1, stamp, referees=officials))
    people = Person.objects.filter(tournament__slug="rcji25")
    names = [(p.first_name.strip().lower(), p.last_name.strip().lower()) for p in people]
    assert len(names) == len(set(names)) == people.count()
    # Two e-mail-less people never collide on the e-mail constraint.
    assert people.filter(email="").count() == people.count()
    assert all(p.status == Person.Status.APPROVED for p in people)
    assert all(p.referee.active for p in people)
    # Referee 057 keeps the stored, untrimmed name: the re-import matched them instead of
    # adding one.
    assert _officials(_match("rcji25", 1)) == {
        ("Referee ", "057"): MatchReferee.Role.MAIN,
        ("Nora", "Newby"): MatchReferee.Role.ASSISTANT,
    }
    main = MatchReferee.objects.get(match=_match("rcji25", 1), role=MatchReferee.Role.MAIN)
    assert main.referee_id == referee.pk
    nora = people.get(first_name="Nora")
    assert RoleAssignment.objects.filter(person=nora, role__is_referee=True).exists()
    assert not PersonAvailability.objects.exists()


def test_a_refresh_changes_only_the_officials_the_feed_changed(rcje26):
    """The feed has 007 (main) and Team 051 on match 1."""
    match = _match("rcje26", 1)
    feed_main = match.match_referees.get(role=MatchReferee.Role.MAIN)
    feed_assistant = match.match_referees.get(role=MatchReferee.Role.ASSISTANT)
    added = MatchRefereeFactory(
        match=match,
        referee=RefereeFactory(tournament=match.tournament),
        role=MatchReferee.Role.RESERVE,
    )

    def refresh(day, *names, **fields):
        if names:
            fields["referees"] = [{"first_name": f, "last_name": last} for f, last in names]
        edit = _republish(1, f"2099-01-{day:02d}T10:00:00", **fields)
        _reimport(rcje26, edit_matches=edit)
        return {mr.referee_id: mr.role for mr in MatchReferee.objects.filter(match=match)}

    kept = {feed_main.referee_id: "main", added.referee_id: "reserve"}
    _reimport(rcje26)  # an unchanged feed
    assert match.match_referees.count() == 3
    feed_assistant.delete()
    assert refresh(2, start="2099-01-01T09:00:00") == kept, "a new time, the same officials"

    # The feed drops both for Nora: the pinned one stays, and stays the main referee.
    set_pinned(match, feed_main.pk, True, actor=rcje26)
    officials = refresh(3, ("Nora", "Newby"))
    nora = Referee.objects.get(person__last_name="Newby")
    assert officials == {**kept, nora.pk: "assistant"}
    assert refresh(4, ("Olga", "Other")).keys() == {
        *kept,
        Referee.objects.get(person__last_name="Other").pk,
    }

    # Once the match is played here, its officials are of record.
    match.refresh_from_db()
    match.status, match.home_goals, match.away_goals = Match.Status.COMPLETED, 7, 1
    match.reported_by, match.reported_at = rcje26, timezone.now()
    match.save()
    before = set(match.match_referees.values_list("referee", flat=True))
    assert refresh(5, ("Nora", "Newby")).keys() == before


class TestStageResync:
    """Existing stages keep their order (match codes embed it) across feed restructures."""

    @pytest.mark.sweep
    def test_stage_inserted_mid_sequence_appends_on_next_free_order(self, rcje26):
        changed = _add_stage("1v1St", "Quarterfinals", position=1)
        for _ in range(2):  # the second refresh matches the new stage by name
            _reimport(rcje26, edit_leagues=changed)
        orders = dict(Stage.objects.filter(league__abbrev="1V1ST").values_list("name", "order"))
        assert orders == {"Round Robin": 1, "Semifinals": 2, "Finals": 3, "Quarterfinals": 4}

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

    @pytest.mark.sweep
    def test_feed_rename_adopts_the_existing_stage(self, rcje26):
        finals = Stage.objects.get(league__abbrev="1V1ST", name="Finals")
        match_pks = set(finals.matches.values_list("pk", flat=True))
        republished = []

        def rename_leagues(payload):
            lg = next(lg for lg in payload["leagues"] if lg["abbrev"] == "1v1St")
            next(s for s in lg["league_stages"] if s["name"] == "Finals")["name"] = "Grand Finale"

        def rename_matches(payload):
            rows = [
                r
                for r in payload["matches"]
                if (r["league"], r["league_stage"]) == ("1vs1 Entry League", "Finals")
            ]
            for row in rows:
                row["league_stage"] = "Grand Finale"
            rows[0].update(start="2099-01-01T09:00:00", last_published=REPUBLISHED)
            republished.append(rows[0]["number"])

        _reimport(rcje26, edit_matches=rename_matches, edit_leagues=rename_leagues)
        finals.refresh_from_db()
        assert (finals.name, finals.order) == ("Grand Finale", 3)
        assert set(finals.matches.values_list("pk", flat=True)) == match_pks
        assert Stage.objects.filter(league__abbrev="1V1ST").count() == 3
        assert finals.matches.get(sequence=republished[0]).scheduled_start.year == 2099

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
    @pytest.mark.sweep
    def test_refuses_foreign_slug_owner_and_other_region(self, db):
        actor = get_user_model().objects.create_superuser(email="su@example.test", password="x")
        owner = TournamentFactory(slug="rcje2025")
        with pytest.raises(ImportConflict):
            _import(actor, "RCJE2025")
        with unlogged_writes("test data: the foreign tournament goes away"):
            owner.delete()
        _import(actor, "RCJE2025")
        seats = TournamentMembership.objects.filter(tournament__slug="rcje2025")
        assert not seats.exists(), "a superuser importer gets no host seat"
        with pytest.raises(ImportConflict):
            _import(actor, "RCJE2025", region_slug="austria")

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

    @pytest.mark.sweep
    def test_reimport_follows_catigoal_identity_and_timezone(self, rcje26):
        t = Tournament.objects.get(slug="rcje26")
        assert t.timezone == "Etc/GMT-1"
        t.slug = "vienna-2026"
        t.save()
        result = _reimport(rcje26, timezone="Europe/Rome")
        assert result.tournament_slug == "vienna-2026"
        assert Tournament.objects.filter(external_ref__catigoal__slug="RCJE26").count() == 1
        t.refresh_from_db()
        assert t.timezone == "Europe/Rome"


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


@pytest.mark.sweep
def test_snapshot_reads_only_catigoal_keyed_rows():
    assert load_snapshot("nope").tournament is None
    t = TournamentFactory(slug="rcjx99", external_ref={"catigoal": {"slug": "RCJX99"}})
    league = LeagueFactory(tournament=t, abbrev="OPEN")
    team = TeamFactory(league=league, external_ref={"catigoal": {"id": 2163}})
    TeamFactory(league=league)
    snapshot = load_snapshot("RCJX99")
    assert snapshot.tournament == t
    assert snapshot.league_pk_by_abbrev == {"OPEN": league.pk}
    assert snapshot.team_pk_by_cid == {2163: team.pk}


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

    @pytest.mark.sweep
    def test_commit_refuses_a_field_restricted_after_the_preview(self, rcje26):
        actor = rcje26
        # Match 1 is new to this import: drop it locally so the plan creates it again.
        Match.objects.filter(pk=_match("rcje26", 1).pk).delete()
        params = ImportParams(region_slug="germany", slug="RCJE26", default_country="BR")
        fixture = feed("RCJE26", keep=GROUP_2_MATCH, edit_matches=_republish(1, pitch=self.PITCH))
        plan = build_plan(fixture, params, load_snapshot("RCJE26"))
        assert not [w for w in plan.warnings if w.kind == "field_not_usable"]
        planned = next(m for m in plan.matches if m.sequence == 1)
        assert planned.action == "create" and planned.field_name == self.PITCH

        # The field is pinned to another league between preview and confirm.
        league_of_1 = League.objects.get(
            tournament__slug="rcje26", abbrev=planned.league_abbrev.upper()
        )
        other = League.objects.filter(tournament__slug="rcje26").exclude(pk=league_of_1.pk)[0]
        Field.objects.get(name=self.PITCH).leagues.set([other])

        result = commit_plan(plan, params, actor=actor)
        assert _match("rcje26", 1).field_id is None
        assert [w.kind for w in result.warnings] == ["field_not_usable"]
        assert "Match 1 " in result.warnings[0].message

    @pytest.mark.sweep
    def test_a_field_listing_the_league_is_still_assigned(self, rcje26):
        actor = rcje26
        match = _match("rcje26", 1)
        Field.objects.get(name=self.PITCH).leagues.set([match.stage.league])
        result = _reimport(actor, edit_matches=_republish(1, pitch=self.PITCH))
        match.refresh_from_db()
        assert match.field.name == self.PITCH
        assert result.warnings == []
