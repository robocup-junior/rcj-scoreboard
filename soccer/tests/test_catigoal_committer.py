"""Committing CatiGoal plans: first import, re-import sync and the refusal rules."""

import re

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Field,
    League,
    Stage,
    StageEntry,
    Team,
    Tournament,
    TournamentMembership,
)
from core.people.models import Person, RoleAssignment
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.catigoal.committer import ImportConflict, commit_plan
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.presenter import plan_to_context
from soccer.catigoal.snapshot import load_snapshot
from soccer.models import (
    Match,
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
)
from soccer.results import standings
from soccer.tests.catigoal_fixtures import feed
from soccer.tests.referee_api_helpers import mint_scorer_token
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

REPUBLISHED = "2099-01-01T10:00:00"


@pytest.fixture
def actor():
    return UserFactory()


def _import(actor, slug, fixture=None, **params):
    """Plan ``fixture`` (default: the cached feed) against the current DB and commit it."""
    params = ImportParams(
        **{"region_slug": "germany", "slug": slug, "default_country": "BR", **params}
    )
    plan = build_plan(fixture or feed(slug), params, load_snapshot(slug))
    return commit_plan(plan, params, actor=actor)


def _republish(number, **fields):
    """A matches-payload edit that re-publishes feed row ``number`` with ``fields``."""

    def edit(payload):
        for row in payload["matches"]:
            if row["number"] == number:
                row.update(fields, last_published=REPUBLISHED)

    return edit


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


@pytest.mark.parametrize(
    "slug, leagues, stages, teams, matches, referees",
    [
        ("RCJI25", 4, 10, 54, 188, 31),
        ("RCJE26", 4, 12, 37, 140, 39),
        ("RCJE2025", 8, 9, 47, 146, 19),
    ],
)
def test_first_import_creates_the_graph(actor, slug, leagues, stages, teams, matches, referees):
    result = _import(actor, slug)
    t = Tournament.objects.get(slug=slug.lower())
    assert t.external_ref["catigoal"]["slug"] == slug
    assert League.objects.filter(tournament=t).count() == leagues
    assert Stage.objects.filter(league__tournament=t).count() == stages
    assert Team.objects.filter(league__tournament=t).count() == teams
    assert Match.objects.filter(stage__league__tournament=t).count() == matches
    assert Referee.objects.filter(tournament=t).count() == referees
    assert (result.created["matches"], result.updated["matches"]) == (matches, 0)
    assert not Match.objects.filter(code="").exists()


def test_imported_stages_are_first_class_soccer_stages(actor):
    _import(actor, "RCJI25")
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

    params = ImportParams(region_slug="germany", slug="RCJI25", default_country="BR")
    plan = build_plan(feed("RCJI25"), params, load_snapshot("RCJI25"))
    for planned in plan.stages:
        if planned.stage_type == "swiss":
            planned.swiss_rounds = 9
    commit_plan(plan, params, actor=actor)
    swiss.soccer_config.refresh_from_db()
    assert swiss.soccer_config.swiss_rounds == 9


def test_multigroup_round_robin_entries_carry_their_group(actor):
    _import(actor, "RCJE26")
    group_phase = Stage.objects.get(league__abbrev="2V2IR", name="Group Phase")
    entries = StageEntry.objects.filter(stage=group_phase)
    assert set(entries.values_list("group", flat=True)) == {1, 2}
    knockout = Stage.objects.filter(stage_type="single_elim").first()
    assert set(StageEntry.objects.filter(stage=knockout).values_list("group", flat=True)) <= {None}


def test_unchanged_reimport_is_a_noop(actor):
    _import(actor, "RCJE26")
    matches, officials = Match.objects.count(), MatchReferee.objects.count()
    result = _import(actor, "RCJE26")
    assert (result.updated["matches"], result.skipped["matches"]) == (0, 140)
    assert result.created["matches"] == 0
    assert (Match.objects.count(), MatchReferee.objects.count()) == (matches, officials)


def _versions():
    return dict(Match.objects.values_list("pk", "version"))


def _republish_all(payload):
    for row in payload["matches"]:
        row["last_published"] = REPUBLISHED


def _swap_teams(number):
    """Re-publish feed row ``number`` with home and away swapped (an FK-only edit)."""

    def edit(payload):
        row = next(r for r in payload["matches"] if r["number"] == number)
        row.update(team1=row["team2"], team2=row["team1"], last_published=REPUBLISHED)

    return edit


@pytest.mark.parametrize(
    "edit, synced",
    [
        (
            _republish(1, start="2099-01-01T09:00:00"),
            lambda m: m.scheduled_start.year == 2099,
        ),
        (
            _republish(1, pitch="Field 5 (1vs1 Standard Kit)"),
            lambda m: m.field.name == "Field 5 (1vs1 Standard Kit)",
        ),
        (_swap_teams(1), lambda m: m.home_team.name == "No Name Penguins"),
    ],
    ids=["scalar", "field", "teams"],
)
def test_reimport_syncs_republished_fixture(actor, edit, synced):
    _import(actor, "RCJE26")
    before = _versions()
    result = _import(actor, "RCJE26", feed("RCJE26", edit_matches=edit))
    assert result.updated["matches"] == 1
    match = _match("rcje26", 1)
    assert synced(match)
    assert _versions() == {**before, match.pk: before[match.pk] + 1}


def test_reimport_leaves_the_published_snapshot_alone(actor):
    """P-5: an import updates the working values; the match reads published with changes."""
    _import(actor, "RCJE26")
    match = _match("rcje26", 1)
    snapshot = match.published_snapshot
    assert snapshot is not None and match.publish_state == "published"
    assert snapshot["duration"] is not None  # fixed at creation
    _import(
        actor,
        "RCJE26",
        feed("RCJE26", edit_matches=_republish(1, start="2099-01-01T09:00:00")),
    )
    match.refresh_from_db()
    assert match.scheduled_start.year == 2099
    assert match.published_snapshot == snapshot
    assert match.publish_state == "changed"


def test_reimport_save_does_not_revert_a_concurrent_unpublish(actor, monkeypatch):
    """V8-8: the import writes the columns it changed, not the whole row, so a publish or
    unpublish that lands while it commits is not undone."""
    _import(actor, "RCJE26")
    match = _match("rcje26", 1)
    real_save = Match.save

    def save_after_a_concurrent_unpublish(self, *args, **kwargs):
        with unlogged_writes("test: a concurrent unpublish"):
            Match.objects.filter(pk=self.pk).update(visibility="internal", published_snapshot=None)
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(Match, "save", save_after_a_concurrent_unpublish)
    _import(
        actor,
        "RCJE26",
        feed("RCJE26", edit_matches=_republish(1, start="2099-01-01T09:00:00")),
    )
    match.refresh_from_db()
    assert match.scheduled_start.year == 2099
    assert match.visibility == "internal" and match.published_snapshot is None


@pytest.mark.parametrize("edit", [None, _republish_all])
def test_refresh_without_fixture_changes_keeps_every_version(actor, edit):
    """A re-published but otherwise identical feed must not 409 a referee app."""
    _import(actor, "RCJE26", import_scores=True)
    before = _versions()
    result = _import(actor, "RCJE26", feed("RCJE26", edit_matches=edit), import_scores=True)
    assert (result.updated["matches"], result.skipped["matches"]) == (0, 140)
    assert _versions() == before
    if edit is not None:
        # The bookkeeping still lands, so the next refresh plans these rows as SKIP.
        assert set(
            Match.objects.values_list("external_ref__catigoal__last_published", flat=True)
        ) == {REPUBLISHED}


@pytest.mark.parametrize(
    "edit, status", [(_republish_all, 200), (_swap_teams(1), 409)], ids=["republish", "teams"]
)
def test_referee_result_after_refresh(actor, client, edit, status):
    """A referee app holding the pre-refresh version only 409s if the refresh changed its row."""
    _import(actor, "RCJE26")
    match = _match("rcje26", 1)
    _, raw, _ = mint_scorer_token(match)
    _import(actor, "RCJE26", feed("RCJE26", edit_matches=edit))
    resp = client.post(
        reverse("soccer_api:match_result"),
        data={"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert resp.status_code == status


def test_republished_row_played_here_keeps_its_version(actor):
    _import(actor, "RCJE26")
    played_here = _match("rcje26", 1)
    played_here.status = Match.Status.COMPLETED
    played_here.home_goals, played_here.away_goals = 7, 1
    played_here.reported_by, played_here.reported_at = actor, timezone.now()
    played_here.save()
    version = played_here.version

    changed = feed("RCJE26", edit_matches=_republish(1, start="2099-01-01T09:00:00"))
    result = _import(actor, "RCJE26", changed)
    assert result.updated["matches"] == 0
    played_here.refresh_from_db()
    assert played_here.version == version
    assert played_here.external_ref["catigoal"]["last_published"] == REPUBLISHED
    assert played_here.scheduled_start.year != 2099


def test_scores_land_on_unplayed_fixtures_only(actor):
    _import(actor, "RCJE26")
    played_here = _match("rcje26", 1)
    played_here.status = Match.Status.COMPLETED
    played_here.home_goals, played_here.away_goals = 7, 1
    played_here.reported_by, played_here.reported_at = actor, timezone.now()
    played_here.save()

    result = _import(actor, "RCJE26", import_scores=True)
    assert result.updated["matches"] >= 1
    played_here.refresh_from_db()
    assert (played_here.home_goals, played_here.away_goals) == (7, 1)
    fixture = _match("rcje26", 2)
    assert fixture.status == Match.Status.COMPLETED
    assert fixture.home_points is not None and fixture.away_points is not None
    assert (fixture.reported_by, fixture.reported_at is not None) == (actor, True)

    stage = Stage.objects.filter(stage_type="round_robin", matches__status="completed").first()
    rows = standings.compute(stage)
    assert any(r.played > 0 for r in rows) and any(r.points > 0 for r in rows)


class TestOfficials:
    def test_first_listed_official_is_main_without_local_eligibility(self, actor):
        _import(actor, "RCJI25")
        assert _officials(_match("rcji25", 1)) == {
            ("Fabian", "Weller"): MatchReferee.Role.MAIN,
            ("Paulo", "Torda"): MatchReferee.Role.ASSISTANT,
            ("Daniel", "Vellone"): MatchReferee.Role.ASSISTANT,
        }
        # CatiGoal is authoritative: bound although no local eligibility rows exist.
        assert not RefereeAvailability.objects.exists()
        assert not RefereeLeagueEligibility.objects.exists()

    def test_reimport_reconciles_changed_officials(self, actor):
        _import(actor, "RCJI25")
        officials = [
            {"first_name": "Paulo", "last_name": "Torda"},
            {"first_name": "Nora", "last_name": "Newby"},
        ]
        _import(actor, "RCJI25", feed("RCJI25", edit_matches=_republish(1, referees=officials)))
        assert _officials(_match("rcji25", 1)) == {
            ("Paulo", "Torda"): MatchReferee.Role.MAIN,
            ("Nora", "Newby"): MatchReferee.Role.ASSISTANT,
        }

    def test_referee_only_republish_counts_as_updated_without_a_version_bump(self, actor):
        _import(actor, "RCJI25")
        before = _versions()
        officials = [{"first_name": "Paulo", "last_name": "Torda"}]
        result = _import(
            actor, "RCJI25", feed("RCJI25", edit_matches=_republish(1, referees=officials))
        )
        assert (result.updated["matches"], result.skipped["matches"]) == (1, 187)
        assert _officials(_match("rcji25", 1)) == {("Paulo", "Torda"): MatchReferee.Role.MAIN}
        assert _versions() == before

    def test_reimport_does_not_duplicate_referee_people(self, actor):
        _import(actor, "RCJI25")
        paulo = Referee.objects.get(person__first_name="Paulo", person__last_name="Torda")
        paulo.person.first_name = "Paulo "  # stored untrimmed
        paulo.person.save(update_fields=["first_name"])
        officials = [
            {"first_name": " paulo ", "last_name": "TORDA"},
            {"first_name": "Nora", "last_name": "Newby"},
        ]
        _import(actor, "RCJI25", feed("RCJI25", edit_matches=_republish(1, referees=officials)))
        _import(actor, "RCJI25", feed("RCJI25", edit_matches=_republish(1, referees=officials)))
        people = Person.objects.filter(tournament__slug="rcji25")
        names = [(p.first_name.strip().lower(), p.last_name.strip().lower()) for p in people]
        assert len(names) == len(set(names)) == 32
        # Two e-mail-less people never collide on the e-mail constraint.
        assert people.filter(email="").count() == 32
        assert all(p.status == Person.Status.APPROVED for p in people)
        assert all(p.referee.active for p in people)
        main = MatchReferee.objects.get(match=_match("rcji25", 1), role=MatchReferee.Role.MAIN)
        assert main.referee_id == paulo.pk
        nora = people.get(first_name="Nora")
        assert RoleAssignment.objects.filter(person=nora, role__is_referee=True).exists()
        assert not RefereeAvailability.objects.exists()

    def test_bye_never_gets_officials(self, actor):
        bye_numbers = []

        def add_ghost_to_first_bye(payload):
            row = next(r for r in payload["matches"] if r.get("team1") and not r.get("team2"))
            row["referees"] = [{"first_name": "Ghost", "last_name": "Ref"}]
            bye_numbers.append(row["number"])

        _import(actor, "RCJI25", feed("RCJI25", edit_matches=add_ghost_to_first_bye))
        bye = _match("rcji25", bye_numbers[0])
        assert bye.is_bye and not _officials(bye)


class TestStageResync:
    """Existing stages keep their order (match codes embed it) across feed restructures."""

    def test_stage_inserted_mid_sequence_appends_on_next_free_order(self, actor):
        _import(actor, "RCJE26")
        changed = feed("RCJE26", edit_leagues=_add_stage("1v1St", "Quarterfinals", position=1))
        for _ in range(2):  # the second refresh matches the new stage by name
            _import(actor, "RCJE26", changed)
        orders = dict(Stage.objects.filter(league__abbrev="1V1ST").values_list("name", "order"))
        assert orders == {"Round Robin": 1, "Semifinals": 2, "Finals": 3, "Quarterfinals": 4}

    def test_local_stage_on_the_planned_order_is_kept(self, actor):
        _import(actor, "RCJE26")
        league = League.objects.get(abbrev="1V1ST")
        Stage.objects.create(
            league=league,
            name="Local Playoffs",
            order=4,
            league_app="soccer",
            stage_type="single_elim",
        )
        _import(actor, "RCJE26", feed("RCJE26", edit_leagues=_add_stage("1v1St", "Grand Final")))
        assert dict(Stage.objects.filter(league=league).values_list("name", "order")) == {
            "Round Robin": 1,
            "Semifinals": 2,
            "Finals": 3,
            "Local Playoffs": 4,
            "Grand Final": 5,
        }

    def test_feed_rename_adopts_the_existing_stage(self, actor):
        _import(actor, "RCJE26")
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

        changed = feed("RCJE26", edit_matches=rename_matches, edit_leagues=rename_leagues)
        _import(actor, "RCJE26", changed)
        finals.refresh_from_db()
        assert (finals.name, finals.order) == ("Grand Finale", 3)
        assert set(finals.matches.values_list("pk", flat=True)) == match_pks
        assert Stage.objects.filter(league__abbrev="1V1ST").count() == 3
        assert finals.matches.get(sequence=republished[0]).scheduled_start.year == 2099

    def test_match_moved_to_a_new_stage_is_left_in_place(self, actor):
        _import(actor, "RCJE26")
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

        changed = feed(
            "RCJE26",
            edit_matches=move_one_final,
            edit_leagues=_add_stage("1v1St", "Grand Finale"),
        )
        _import(actor, "RCJE26", changed)
        assert Match.objects.count() == n_matches
        match = Match.objects.get(
            stage__league__abbrev="1V1ST", external_ref__catigoal__number=moved[0]
        )
        assert match.stage.name == "Finals"


class TestTournamentIdentity:
    def test_refuses_foreign_slug_owner_and_other_region(self, actor):
        TournamentFactory(slug="rcje26")
        with pytest.raises(ImportConflict):
            _import(actor, "RCJE26")
        _import(actor, "RCJI25")
        with pytest.raises(ImportConflict):
            _import(actor, "RCJI25", region_slug="austria")

    def test_refuses_to_reimport_into_an_archived_tournament(self, actor):
        _import(actor, "RCJE26")
        t = Tournament.objects.get(slug="rcje26")
        t.is_archived = True
        t.save()
        before = Match.objects.filter(stage__league__tournament=t).count()
        with pytest.raises(ImportConflict, match="archived"):
            _import(actor, "RCJE26", import_scores=True)
        assert Match.objects.filter(stage__league__tournament=t).count() == before
        assert not Match.objects.filter(
            stage__league__tournament=t, status=Match.Status.COMPLETED
        ).exists()

    def test_reimport_follows_catigoal_identity_and_timezone(self, actor):
        _import(actor, "RCJE26")
        t = Tournament.objects.get(slug="rcje26")
        assert t.timezone == "Etc/GMT-1"
        t.slug = "vienna-2026"
        t.save()
        result = _import(actor, "RCJE26", timezone="Europe/Rome")
        assert result.tournament_slug == "vienna-2026"
        assert Tournament.objects.filter(external_ref__catigoal__slug="RCJE26").count() == 1
        t.refresh_from_db()
        assert t.timezone == "Europe/Rome"

    @pytest.mark.parametrize("superuser", [False, True])
    def test_only_non_superuser_importer_gets_a_host_seat(self, actor, superuser):
        if superuser:
            actor = get_user_model().objects.create_superuser(email="su@example.test", password="x")
        _import(actor, "RCJE26")
        seats = TournamentMembership.objects.filter(tournament__slug="rcje26")
        expected = [] if superuser else [(actor.pk, TournamentMembership.Role.HOST)]
        assert list(seats.values_list("user", "role")) == expected


def test_reimport_refuses_a_non_soccer_league_with_the_same_abbrev(actor):
    _import(actor, "RCJE26")
    with unlogged_writes("test data: a non-soccer league"):
        League.objects.filter(abbrev="1V1ST").update(
            league_type=League.Type.RESCUE, points_win=None, points_draw=None, points_loss=None
        )
    with pytest.raises(ImportConflict):
        _import(actor, "RCJE26")
    league = League.objects.get(abbrev="1V1ST")
    assert league.league_type == League.Type.RESCUE
    assert league.points_win is None


def test_snapshot_reads_only_catigoal_keyed_rows():
    assert load_snapshot("nope").tournament is None
    t = TournamentFactory(slug="rcji25", external_ref={"catigoal": {"slug": "RCJI25"}})
    league = LeagueFactory(tournament=t, abbrev="OPEN")
    team = TeamFactory(league=league, external_ref={"catigoal": {"id": 2163}})
    TeamFactory(league=league)
    snapshot = load_snapshot("RCJI25")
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

    def test_plan_reports_the_field_and_leaves_it_unset(self, actor):
        _import(actor, "RCJE26")
        match = self._restrict_pitch_away_from_match_1()
        before = match.field_id
        params = ImportParams(region_slug="germany", slug="RCJE26", default_country="BR")
        fixture = feed("RCJE26", edit_matches=_republish(1, pitch=self.PITCH))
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

    def test_commit_refuses_a_field_restricted_after_the_preview(self, actor):
        _import(actor, "RCJE26")
        # Match 1 is new to this import: drop it locally so the plan creates it again.
        Match.objects.filter(pk=_match("rcje26", 1).pk).delete()
        params = ImportParams(region_slug="germany", slug="RCJE26", default_country="BR")
        fixture = feed("RCJE26", edit_matches=_republish(1, pitch=self.PITCH))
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

    def test_a_field_listing_the_league_is_still_assigned(self, actor):
        _import(actor, "RCJE26")
        match = _match("rcje26", 1)
        Field.objects.get(name=self.PITCH).leagues.set([match.stage.league])
        result = _import(
            actor, "RCJE26", feed("RCJE26", edit_matches=_republish(1, pitch=self.PITCH))
        )
        match.refresh_from_db()
        assert match.field.name == self.PITCH
        assert result.warnings == []


@pytest.mark.parametrize("group", ["rescue", "room"])
def test_reimport_stops_when_a_pitch_name_belongs_to_another_location_group(actor, group):
    _import(actor, "RCJE26")
    pitch = Field.objects.filter(tournament__slug="rcje26").order_by("pk").first()
    with unlogged_writes("test data: the pitch becomes another kind of location"):
        Field.objects.filter(pk=pitch.pk).update(group=group)

    with pytest.raises(ImportConflict, match=re.escape(pitch.name)):
        _import(actor, "RCJE26")

    pitch.refresh_from_db()
    assert pitch.group == group
    assert not Field.objects.filter(tournament__slug="rcje26", name=pitch.name, group="soccer")
