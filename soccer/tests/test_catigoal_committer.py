import pytest
from django.utils import timezone as djtz

from core.models import League, Stage, Team, Tournament
from core.tests.factories import RegionFactory, UserFactory
from soccer.catigoal.client import RawFeed
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot
from soccer.models import Match, Referee
from soccer.tests.catigoal_fixtures import load_payload, parsed_feed


@pytest.mark.django_db
def test_commit_creates_full_graph_rcje26():
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJE26")
    params = ImportParams(region_slug="europe", slug="RCJE26")
    plan = build_plan(feed, params, ExistingSnapshot.empty())

    result = commit_plan(plan, params, actor=actor)

    t = Tournament.objects.get(slug="rcje26")
    assert t.external_ref["catigoal"]["slug"] == "RCJE26"
    assert League.objects.filter(tournament=t).count() == 4
    assert Stage.objects.filter(league__tournament=t).count() == 12
    assert Team.objects.filter(league__tournament=t).count() == 37
    assert Match.objects.filter(stage__league__tournament=t).count() == 140
    assert Referee.objects.filter(tournament=t).count() == 39
    assert result.created["matches"] == 140


@pytest.mark.django_db
def test_commit_bye_is_canonical_and_match_has_code():
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJI25")
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    plan = build_plan(feed, params, ExistingSnapshot.empty())

    commit_plan(plan, params, actor=actor)

    byes = Match.objects.filter(is_bye=True)
    assert byes.exists()
    b = byes.first()
    assert b.status == "completed" and b.home_goals == 10 and b.away_goals == 0
    assert b.code  # auto-generated code present
    swiss = Match.objects.filter(stage__stage_type="swiss", is_bye=False).first()
    assert swiss.stage_round is not None


@pytest.mark.django_db
def test_reimport_is_idempotent_noop():
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJE26")
    params = ImportParams(region_slug="europe", slug="RCJE26")

    plan1 = build_plan(feed, params, ExistingSnapshot.empty())
    commit_plan(plan1, params, actor=actor)
    n_after_first = Match.objects.count()

    snap = load_snapshot("RCJE26")
    plan2 = build_plan(feed, params, snap)
    result2 = commit_plan(plan2, params, actor=actor)

    assert Match.objects.count() == n_after_first
    assert result2.created["matches"] == 0
    assert result2.skipped["matches"] == 140


@pytest.mark.django_db
def test_commit_creates_soccer_stage_config():
    # Imported stages must be first-class: each carries a SoccerStageConfig so
    # standings / Swiss next-round / single-elim capacity can read it.
    from soccer.models import SoccerStageConfig  # noqa: F401  (DoesNotExist via attr)

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    commit_plan(
        build_plan(parsed_feed("RCJI25"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcji25")
    stages = Stage.objects.filter(league__tournament=t)
    assert stages.count() == 10
    assert all(hasattr(s, "soccer_config") for s in stages)
    assert stages.filter(stage_type="swiss").first().soccer_config.swiss_rounds == 7
    assert stages.filter(stage_type="round_robin").first().soccer_config.rr_legs == 1
    assert stages.filter(stage_type="single_elim").first().soccer_config.se_bracket_size == 2


@pytest.mark.django_db
def test_reimport_syncs_changed_fixture_fields():
    # A re-published feed row (new start + advanced last_published) updates the
    # local scheduled fixture, not just its external_ref.
    import copy

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcje26")
    m = Match.objects.get(stage__league__tournament=t, sequence=1)
    old_start = m.scheduled_start

    payload = copy.deepcopy(load_payload("RCJE26", "matches"))
    for row in payload["matches"]:
        if row["number"] == 1:
            row["start"] = "2099-01-01T09:00:00"
            row["last_published"] = "2099-01-01T10:00:00"
    feed2 = parse_feed(
        RawFeed(
            slug="RCJE26",
            base_url="https://catigoal.com",
            matches_payload=payload,
            leagues_payload=load_payload("RCJE26", "leagues"),
        )
    )
    result = commit_plan(build_plan(feed2, params, load_snapshot("RCJE26")), params, actor=actor)

    m.refresh_from_db()
    assert result.updated["matches"] == 1
    assert m.scheduled_start != old_start
    assert m.scheduled_start.year == 2099


@pytest.mark.django_db
def test_commit_persists_import_settings_for_refresh():
    # The refresh button reconstructs ImportParams from external_ref, so the
    # committer must store the host's default_country + import_scores there.
    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(
        region_slug="europe", slug="RCJE26", default_country="AT", import_scores=True
    )
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    cat = Tournament.objects.get(slug="rcje26").external_ref["catigoal"]
    assert cat["default_country"] == "AT"
    assert cat["import_scores"] is True


@pytest.mark.django_db
def test_imported_scores_populate_standings():
    # Issue #106: standings are recomputed locally from results. Importing with
    # scores must therefore yield non-empty standings (teams with games played),
    # whereas a scores-off import leaves them at zero.
    from soccer import standings

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26", import_scores=True)
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcje26")
    stage = (
        Stage.objects.filter(
            league__tournament=t, stage_type="round_robin", matches__status="completed"
        )
        .distinct()
        .first()
    )
    assert stage is not None
    rows = standings.compute(stage)
    assert rows, "standings should list the stage's teams"
    assert any(r.played > 0 for r in rows), "imported results should count toward standings"
    assert any(r.points > 0 for r in rows)


@pytest.mark.django_db
def test_import_scores_commits_completed_results():
    # With import_scores, both-team RCJE26 matches land as completed results
    # carrying goals + recomputed points + reporter fields.
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJE26")
    params = ImportParams(region_slug="europe", slug="RCJE26", import_scores=True)
    commit_plan(build_plan(feed, params, ExistingSnapshot.empty()), params, actor=actor)

    t = Tournament.objects.get(slug="rcje26")
    completed = Match.objects.filter(
        stage__league__tournament=t, is_bye=False, status=Match.Status.COMPLETED
    )
    assert completed.exists()
    m = completed.first()
    assert m.home_goals is not None and m.away_goals is not None
    assert m.home_points is not None and m.away_points is not None
    assert m.reported_by_id == actor.id and m.reported_at is not None


@pytest.mark.django_db
def test_import_scores_off_then_reimport_on_applies_to_scheduled():
    # Import without scores (scheduled fixtures), then re-import WITH scores on
    # the same unchanged feed: still-unplayed fixtures pick up the result.
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJE26")
    p_off = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(build_plan(feed, p_off, ExistingSnapshot.empty()), p_off, actor=actor)
    t = Tournament.objects.get(slug="rcje26")
    m = Match.objects.get(stage__league__tournament=t, sequence=1)
    assert m.status == Match.Status.SCHEDULED

    p_on = ImportParams(region_slug="europe", slug="RCJE26", import_scores=True)
    result = commit_plan(build_plan(feed, p_on, load_snapshot("RCJE26")), p_on, actor=actor)

    m.refresh_from_db()
    assert m.status == Match.Status.COMPLETED
    assert m.home_goals is not None and m.reported_by_id == actor.id
    assert result.updated["matches"] >= 1


@pytest.mark.django_db
def test_reimport_with_scores_never_clobbers_local_result():
    # A result played HERE (scheduled -> completed via the app) must survive a
    # re-import even with import_scores on: the committer only writes onto rows
    # still in SCHEDULED state.
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJE26")
    p_off = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(build_plan(feed, p_off, ExistingSnapshot.empty()), p_off, actor=actor)

    t = Tournament.objects.get(slug="rcje26")
    m = Match.objects.get(stage__league__tournament=t, sequence=1)
    # Score it locally with values that differ from the feed.
    m.status = Match.Status.COMPLETED
    m.home_goals, m.away_goals = 7, 1
    m.home_points, m.away_points = None, None  # auto-compute
    m.reported_by = actor
    m.reported_at = djtz.now()
    m.save()

    p_on = ImportParams(region_slug="europe", slug="RCJE26", import_scores=True)
    commit_plan(build_plan(feed, p_on, load_snapshot("RCJE26")), p_on, actor=actor)

    m.refresh_from_db()
    assert (m.home_goals, m.away_goals) == (7, 1)  # local result preserved


@pytest.mark.django_db
def test_commit_assigns_match_referees_with_roles():
    # The feed lists officials per match; the committer binds them via
    # MatchReferee with the first entry as main and the rest as assistants.
    from soccer.models import MatchReferee

    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = parsed_feed("RCJI25")
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    commit_plan(build_plan(feed, params, ExistingSnapshot.empty()), params, actor=actor)

    t = Tournament.objects.get(slug="rcji25")
    m = Match.objects.get(stage__league__tournament=t, sequence=1)
    assigns = {
        (mr.referee.first_name, mr.referee.last_name): mr.role
        for mr in MatchReferee.objects.filter(match=m)
    }
    assert assigns == {
        ("Fabian", "Weller"): MatchReferee.Role.MAIN,
        ("Paulo", "Torda"): MatchReferee.Role.ASSISTANT,
        ("Daniel", "Vellone"): MatchReferee.Role.ASSISTANT,
    }


@pytest.mark.django_db
def test_match_referees_bypass_local_validation():
    # CatiGoal is authoritative for officials; the import binds them even though
    # no local RefereeAvailability / RefereeLeagueEligibility rows exist (which
    # MatchReferee.clean() would otherwise require). bulk_create is the bypass.
    from soccer.models import MatchReferee, RefereeAvailability, RefereeLeagueEligibility

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    commit_plan(
        build_plan(parsed_feed("RCJI25"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcji25")
    assert MatchReferee.objects.filter(match__stage__league__tournament=t).exists()
    # Precondition of the bypass: none of the supporting rows were imported.
    assert not RefereeAvailability.objects.filter(referee__tournament=t).exists()
    assert not RefereeLeagueEligibility.objects.filter(referee__tournament=t).exists()


@pytest.mark.django_db
def test_reimport_syncs_changed_match_referees():
    # A re-published match row with a changed referee set is fully reconciled:
    # new officials added, dropped ones removed, and roles updated in place.
    import copy

    from soccer.models import MatchReferee

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    commit_plan(
        build_plan(parsed_feed("RCJI25"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcji25")
    m = Match.objects.get(stage__league__tournament=t, sequence=1)

    payload = copy.deepcopy(load_payload("RCJI25", "matches"))
    for row in payload["matches"]:
        if row["number"] == 1:
            row["referees"] = [
                {"first_name": "Paulo", "last_name": "Torda"},  # kept, promoted to main
                {"first_name": "Nora", "last_name": "Newby"},  # new assistant
            ]
            row["last_published"] = "2099-01-01T10:00:00"
    feed2 = parse_feed(
        RawFeed(
            slug="RCJI25",
            base_url="https://catigoal.com",
            matches_payload=payload,
            leagues_payload=load_payload("RCJI25", "leagues"),
        )
    )
    commit_plan(build_plan(feed2, params, load_snapshot("RCJI25")), params, actor=actor)

    assigns = {
        (mr.referee.first_name, mr.referee.last_name): mr.role
        for mr in MatchReferee.objects.filter(match=m)
    }
    assert assigns == {
        ("Paulo", "Torda"): MatchReferee.Role.MAIN,
        ("Nora", "Newby"): MatchReferee.Role.ASSISTANT,
    }


@pytest.mark.django_db
def test_reimport_match_referees_idempotent():
    # An unchanged feed re-import leaves the assignment set exactly as-is (no
    # duplicate rows, no churn).
    from soccer.models import MatchReferee

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    commit_plan(
        build_plan(parsed_feed("RCJI25"), params, ExistingSnapshot.empty()), params, actor=actor
    )
    n = MatchReferee.objects.count()
    assert n > 0

    commit_plan(
        build_plan(parsed_feed("RCJI25"), params, load_snapshot("RCJI25")), params, actor=actor
    )
    assert MatchReferee.objects.count() == n


@pytest.mark.django_db
def test_bye_match_never_gets_referees():
    # A bye carries no on-field play; even if the feed lists officials on it,
    # the importer must not bind them (mirrors the MatchReferee bye guard).
    import copy

    from soccer.models import MatchReferee

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")

    payload = copy.deepcopy(load_payload("RCJI25", "matches"))
    bye_num = None
    for row in payload["matches"]:
        if row.get("team1") and not row.get("team2"):
            row["referees"] = [{"first_name": "Ghost", "last_name": "Ref"}]
            bye_num = row["number"]
            break
    assert bye_num is not None, "fixture should contain a bye row"

    feed = parse_feed(
        RawFeed(
            slug="RCJI25",
            base_url="https://catigoal.com",
            matches_payload=payload,
            leagues_payload=load_payload("RCJI25", "leagues"),
        )
    )
    commit_plan(build_plan(feed, params, ExistingSnapshot.empty()), params, actor=actor)

    t = Tournament.objects.get(slug="rcji25")
    m = Match.objects.get(stage__league__tournament=t, sequence=bye_num)
    assert m.is_bye
    assert not MatchReferee.objects.filter(match=m).exists()


def _feed_with_extra_stage(slug, league_abbrev, stage_name, position):
    """Re-parse the leagues payload with ``stage_name`` inserted into one
    league's stage list at ``position`` (feed order = planner order input)."""
    import copy

    payload = copy.deepcopy(load_payload(slug, "leagues"))
    for lg in payload["leagues"]:
        if lg["abbrev"] == league_abbrev:
            lg["league_stages"].insert(
                position, {"name": stage_name, "standings_publishing_state": "UNPUBLISHED"}
            )
    return parse_feed(
        RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=payload,
        )
    )


@pytest.mark.django_db
def test_refresh_with_feed_stage_inserted_mid_sequence_appends_free_order():
    # Regression (prod 500): the planner re-derives gap-free per-league stage
    # orders from the CURRENT feed, so a stage newly published mid-sequence
    # planned an order an existing (different-named) stage already holds ->
    # IntegrityError on core_stage_league_order_uniq. Existing stages must keep
    # their orders (match codes embed the order and fixture placeholders
    # reference those codes), so the new stage lands on the next free order.
    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    # Feed now publishes "Quarterfinals" between Round Robin and Semifinals.
    feed2 = _feed_with_extra_stage("RCJE26", "1v1St", "Quarterfinals", position=1)
    commit_plan(build_plan(feed2, params, load_snapshot("RCJE26")), params, actor=actor)

    stages = {s.name: s.order for s in Stage.objects.filter(league__abbrev="1V1ST")}
    # Existing stages untouched; the new stage appended after them.
    assert stages == {"Round Robin": 1, "Semifinals": 2, "Finals": 3, "Quarterfinals": 4}

    # A further refresh with the same feed is idempotent (matched by name).
    commit_plan(build_plan(feed2, params, load_snapshot("RCJE26")), params, actor=actor)
    assert Stage.objects.filter(league__abbrev="1V1ST").count() == 4


@pytest.mark.django_db
def test_refresh_with_local_stage_occupying_planned_order():
    # Regression (prod 500 variant): the organizer hand-built a local stage
    # (e.g. finals CatiGoal hadn't published yet) at the order the feed's newly
    # published stage plans. The import must keep the local stage as-is and
    # place the feed stage on the next free order instead of crashing.
    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    lg = League.objects.get(abbrev="1V1ST")
    Stage.objects.create(
        league=lg, name="Local Playoffs", order=4, league_app="soccer", stage_type="single_elim"
    )

    # Feed appends its own 4th stage -> planned order 4 collides with the
    # hand-built stage.
    feed2 = _feed_with_extra_stage("RCJE26", "1v1St", "Grand Final", position=3)
    commit_plan(build_plan(feed2, params, load_snapshot("RCJE26")), params, actor=actor)

    stages = {s.name: s.order for s in Stage.objects.filter(league=lg)}
    assert stages == {
        "Round Robin": 1,
        "Semifinals": 2,
        "Finals": 3,
        "Local Playoffs": 4,
        "Grand Final": 5,
    }


@pytest.mark.django_db
def test_refresh_after_feed_stage_rename_adopts_existing_stage():
    # When CatiGoal renames an already-imported stage, its matches (identified
    # tournament-wide by feed number) still live in the local old-name stage.
    # The committer must recognize the rename via that match ownership and
    # rename the existing stage in place — keeping its order, matches, codes
    # and placeholders — instead of appending an empty duplicate and crashing
    # in the match UPDATE path (Codex P2 on #132).
    import copy

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    old_stage = Stage.objects.get(league__abbrev="1V1ST", name="Finals")
    match_pks = set(old_stage.matches.values_list("pk", flat=True))
    assert match_pks

    # Feed renames "Finals" -> "Grand Finale" (leagues list + every match row)
    # and re-publishes one of its matches with a new start.
    leagues = copy.deepcopy(load_payload("RCJE26", "leagues"))
    for lg in leagues["leagues"]:
        for st in lg["league_stages"]:
            if lg["abbrev"] == "1v1St" and st["name"] == "Finals":
                st["name"] = "Grand Finale"
    matches = copy.deepcopy(load_payload("RCJE26", "matches"))
    for row in matches["matches"]:
        if row["league"] == "1vs1 Entry League" and row["league_stage"] == "Finals":
            row["league_stage"] = "Grand Finale"
    renamed_num = None
    for row in matches["matches"]:
        if row["league_stage"] == "Grand Finale":
            row["start"] = "2099-01-01T09:00:00"
            row["last_published"] = "2099-01-01T10:00:00"
            renamed_num = row["number"]
            break
    feed2 = parse_feed(
        RawFeed(
            slug="RCJE26",
            base_url="https://catigoal.com",
            matches_payload=matches,
            leagues_payload=leagues,
        )
    )
    commit_plan(build_plan(feed2, params, load_snapshot("RCJE26")), params, actor=actor)

    old_stage.refresh_from_db()
    assert old_stage.name == "Grand Finale"
    assert old_stage.order == 3  # order (and thus match codes) untouched
    assert set(old_stage.matches.values_list("pk", flat=True)) == match_pks
    assert Stage.objects.filter(league__abbrev="1V1ST").count() == 3  # no duplicate
    updated = Match.objects.get(stage=old_stage, sequence=renamed_num)
    assert updated.scheduled_start.year == 2099


@pytest.mark.django_db
def test_refresh_match_moved_to_new_stage_skips_instead_of_crashing():
    # A feed restructure that MOVES an existing match number into a new stage
    # is ambiguous (the old stage keeps other matches, so it is not a rename).
    # The committer must not 500 on the UPDATE path's stage-scoped get() and
    # must not duplicate the feed number into the new stage; the local row is
    # left where it is.
    import copy

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )
    n_matches = Match.objects.count()

    leagues = copy.deepcopy(load_payload("RCJE26", "leagues"))
    for lg in leagues["leagues"]:
        if lg["abbrev"] == "1v1St":
            lg["league_stages"].append(
                {"name": "Grand Finale", "standings_publishing_state": "UNPUBLISHED"}
            )
    matches = copy.deepcopy(load_payload("RCJE26", "matches"))
    moved_num = None
    for row in matches["matches"]:
        if row["league"] == "1vs1 Entry League" and row["league_stage"] == "Finals":
            row["league_stage"] = "Grand Finale"  # moved, Finals keeps its other match
            row["last_published"] = "2099-01-01T10:00:00"
            moved_num = row["number"]
            break
    feed2 = parse_feed(
        RawFeed(
            slug="RCJE26",
            base_url="https://catigoal.com",
            matches_payload=matches,
            leagues_payload=leagues,
        )
    )
    commit_plan(build_plan(feed2, params, load_snapshot("RCJE26")), params, actor=actor)

    assert Match.objects.count() == n_matches  # nothing duplicated
    moved = Match.objects.get(
        stage__league__abbrev="1V1ST", external_ref__catigoal__number=moved_num
    )
    assert moved.stage.name == "Finals"  # left in place


@pytest.mark.django_db
def test_commit_refuses_foreign_slug_collision():
    # A non-CatiGoal tournament already owns the slug -> refuse to merge into it
    # rather than silently attaching the imported graph (cross-region hazard).
    from core.tests.factories import TournamentFactory
    from soccer.catigoal.committer import ImportConflict

    RegionFactory(slug="europe")
    actor = UserFactory()
    TournamentFactory(slug="rcje26")  # pre-existing, no CatiGoal external_ref
    params = ImportParams(region_slug="europe", slug="RCJE26")
    plan = build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty())
    with pytest.raises(ImportConflict):
        commit_plan(plan, params, actor=actor)


@pytest.mark.django_db
def test_reimport_after_local_slug_rename_updates_same_tournament():
    # Resolve by CatiGoal identity, not slug: a renamed local tournament must
    # not spawn a duplicate on re-import.
    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcje26")
    t.slug = "vienna-2026"
    t.save()

    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, load_snapshot("RCJE26")), params, actor=actor
    )

    assert Tournament.objects.filter(external_ref__catigoal__slug="RCJE26").count() == 1
    assert not Tournament.objects.filter(slug="rcje26").exists()


@pytest.mark.django_db
def test_commit_grants_host_membership_to_nonsuperuser_actor():
    from core.models import TournamentMembership

    RegionFactory(slug="europe")
    actor = UserFactory()  # non-superuser region admin
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcje26")
    m = TournamentMembership.objects.get(user=actor, tournament=t)
    assert m.role == TournamentMembership.Role.HOST


@pytest.mark.django_db
def test_commit_no_membership_for_superuser_actor():
    from django.contrib.auth import get_user_model

    from core.models import TournamentMembership

    RegionFactory(slug="europe")
    admin = get_user_model().objects.create_superuser(email="su@example.test", password="x")
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=admin
    )

    t = Tournament.objects.get(slug="rcje26")
    assert not TournamentMembership.objects.filter(tournament=t).exists()


@pytest.mark.django_db
def test_reimport_updates_soccer_config():
    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    commit_plan(
        build_plan(parsed_feed("RCJI25"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcji25")
    sw = Stage.objects.get(league__tournament=t, league__abbrev="OPEN", stage_type="swiss")
    assert sw.soccer_config.swiss_rounds == 7

    plan2 = build_plan(parsed_feed("RCJI25"), params, load_snapshot("RCJI25"))
    for ps in plan2.stages:
        if ps.stage_type == "swiss":
            ps.swiss_rounds = 9
    commit_plan(plan2, params, actor=actor)
    sw.soccer_config.refresh_from_db()
    assert sw.soccer_config.swiss_rounds == 9


@pytest.mark.django_db
def test_commit_refuses_cross_region_reimport():
    # A slug imported into region A must not be re-importable/updatable from
    # region B by identity alone (cross-region authorization — Codex P1).
    from soccer.catigoal.committer import ImportConflict

    RegionFactory(slug="europe")
    RegionFactory(slug="other")
    actor = UserFactory()
    p1 = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(build_plan(parsed_feed("RCJE26"), p1, ExistingSnapshot.empty()), p1, actor=actor)

    p2 = ImportParams(region_slug="other", slug="RCJE26")
    with pytest.raises(ImportConflict):
        commit_plan(build_plan(parsed_feed("RCJE26"), p2, load_snapshot("RCJE26")), p2, actor=actor)


@pytest.mark.django_db
def test_reimport_updates_tournament_timezone_from_override():
    # A corrected --timezone on re-import must be applied to the existing
    # tournament so changed fixtures are parsed with it (Codex P2).
    RegionFactory(slug="europe")
    actor = UserFactory()
    p1 = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(build_plan(parsed_feed("RCJE26"), p1, ExistingSnapshot.empty()), p1, actor=actor)
    t = Tournament.objects.get(slug="rcje26")
    assert t.timezone == "Etc/GMT-1"  # from the feed

    p2 = ImportParams(region_slug="europe", slug="RCJE26", timezone="Europe/Rome")
    commit_plan(build_plan(parsed_feed("RCJE26"), p2, load_snapshot("RCJE26")), p2, actor=actor)
    t.refresh_from_db()
    assert t.timezone == "Europe/Rome"


@pytest.mark.django_db
def test_commit_sets_stage_entry_group_for_multigroup_rr():
    # Imported multi-group RR stages must carry StageEntry.group so per-group
    # standings render (run_state/standings filter on it) — Codex P2.
    from core.models import StageEntry

    RegionFactory(slug="europe")
    actor = UserFactory()
    params = ImportParams(region_slug="europe", slug="RCJE26")
    commit_plan(
        build_plan(parsed_feed("RCJE26"), params, ExistingSnapshot.empty()), params, actor=actor
    )

    t = Tournament.objects.get(slug="rcje26")
    gp = Stage.objects.get(league__tournament=t, league__abbrev="2V2IR", name="Group Phase")
    assert set(StageEntry.objects.filter(stage=gp).values_list("group", flat=True)) == {1, 2}
    # A single-elim stage carries no group.
    se = Stage.objects.filter(league__tournament=t, stage_type="single_elim").first()
    assert set(StageEntry.objects.filter(stage=se).values_list("group", flat=True)) <= {None}
