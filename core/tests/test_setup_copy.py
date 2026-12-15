"""Copy a tournament's setup into a new one (#310 W7)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import (
    Field,
    PersonQualification,
    Qualification,
    Role,
    RoleAssignment,
    RoleRequirement,
    Stage,
    Team,
    Tournament,
    TournamentMembership,
)
from core.roles import ROLES
from core.setup.copy_tournament import copy_setup
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    PersonFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_event_block,
)
from inspection.tests.factories import LeagueInspectionFactory
from interviews.models import Interview, InterviewAssignment, InterviewScore
from interviews.tests.factories import (
    InterviewFactory,
    InterviewTemplateFactory,
    interviewer_user,
    score_by_title,
)
from rescue.models import (
    RescueLeagueConfig,
    RescuePublishing,
    RescueRankingConfig,
    RescueRound,
)
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory
from soccer.models import (
    FieldAvailability,
    LeagueScheduleOverrides,
)
from soccer.tests.factories import (
    MatchFactory,
    RefereeFactory,
    SoccerStageConfigFactory,
)
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

D = datetime.date


@pytest.fixture
def source():
    """A three-day tournament with a full setup and some people and results."""
    t = TournamentFactory(
        name="Last Year",
        slug="last-year",
        start_date=D(2025, 7, 1),
        end_date=D(2025, 7, 3),
        day_starts_at=datetime.time(9),
        day_ends_at=datetime.time(18),
    )
    schedule = t.schedule_template
    schedule.default_match_duration = datetime.timedelta(minutes=45)
    schedule.grid_anchor = datetime.time(10)
    schedule.referees_per_match = 2
    schedule.save()
    sir = LeagueFactory(
        tournament=t,
        name="Soccer Infrared",
        abbrev="SIR",
        order=1,
        catalog_key="soccer_infrared",
        table_type="2v2",
        day_starts_at=datetime.time(10),
        day_ends_at=datetime.time(16),
    )
    LeagueFactory(tournament=t, name="Soccer Vision", abbrev="SV", order=2)
    LeagueScheduleOverrides.objects.create(
        league=sir, match_duration=datetime.timedelta(minutes=30), grid_anchor=datetime.time(11)
    )
    swiss = StageFactory(league=sir, name="Swiss", order=1, stage_type="swiss")
    SoccerStageConfigFactory(stage=swiss, rr_legs=None, swiss_rounds=4)
    finals = StageFactory(league=sir, name="Finals", order=2, stage_type="single_elim")
    SoccerStageConfigFactory(
        stage=finals,
        rr_legs=None,
        se_bracket_size=4,
        seed_source_stage=swiss,
        takes_to_place=4,
    )
    table = FieldFactory(tournament=t, name="Table 1", short_name="T1", table_type="2v2")
    table.leagues.set([sir])
    for day in (1, 2, 3):
        FieldAvailability.objects.create(
            field=table, date=D(2025, 7, day), starts_at=datetime.time(9), ends_at=datetime.time(17)
        )
    make_event_block(
        tournament=t,
        name="Opening",
        date=D(2025, 7, 1),
        starts_at=datetime.time(9),
        ends_at=datetime.time(9, 45),
        kind="blocked",
        grid_after="restart",
    )
    make_event_block(
        tournament=t,
        name="Awards",
        date=D(2025, 7, 3),
        starts_at=datetime.time(15),
        ends_at=datetime.time(16),
        kind="blocked",
        grid_after="keep",
        leagues=[sir],
    )
    LeagueInspectionFactory(league=sir, category="infrared", robots_per_team=2, mode="every_game")
    RescueFieldFactory(tournament=t, name="Arena 1")
    template = InterviewTemplateFactory(tournament=t, name="Our interview")
    interview = InterviewFactory(
        league=sir, template=template, name="Team talk", interviewers_per_team=3
    )
    # People and results, which must never be copied.
    team = TeamFactory(league=sir)
    RefereeFactory(tournament=t)
    PersonFactory(tournament=t)
    score_by_title(interview, team, interviewer_user(t), {"Design": 5}, comments={"all": "x"})
    give_permission(UserFactory(), t, "soccer.inspector")
    TournamentMembership.objects.create(user=UserFactory(), tournament=t, role="host")
    MatchFactory(stage=finals, home_team=team)
    return t


def _target(**kw):
    return TournamentFactory(
        name="This Year", slug="this-year", start_date=D(2026, 8, 10), end_date=D(2026, 8, 12), **kw
    )


def test_the_setup_is_copied_and_remapped(source):
    target = _target()
    report = copy_setup(source, target)
    target.refresh_from_db()
    assert target.setup_template == "copy:last-year"
    assert (target.day_starts_at, target.day_ends_at) == (datetime.time(9), datetime.time(18))
    schedule = target.schedule_template
    assert (schedule.default_match_duration, schedule.grid_anchor, schedule.referees_per_match) == (
        datetime.timedelta(minutes=45),
        datetime.time(10),
        2,
    )
    sir, sv = target.leagues.order_by("order")
    assert (sir.abbrev, sir.catalog_key, sir.table_type, sir.day_starts_at) == (
        "SIR",
        "soccer_infrared",
        "2v2",
        datetime.time(10),
    )
    assert sv.abbrev == "SV" and sir.pk != source.leagues.get(abbrev="SIR").pk
    assert (sir.schedule_overrides.match_duration, sir.schedule_overrides.grid_anchor) == (
        datetime.timedelta(minutes=30),
        datetime.time(11),
    )
    swiss, finals = (s.soccer_config for s in sir.stages.order_by("order"))
    assert (swiss.swiss_rounds, swiss.takes_to_place) == (4, None)
    assert finals.seed_source_stage == swiss.stage  # remapped to the copy, not the source
    assert finals.takes_to_place == 4
    assert finals.seed_source_stage.league == sir
    table = target.fields.get(group="soccer")
    assert (table.name, table.short_name, table.table_type) == ("Table 1", "T1", "2v2")
    assert list(table.leagues.all()) == [sir]
    assert list(table.availability.order_by("date").values_list("date", flat=True)) == [
        D(2026, 8, 10),
        D(2026, 8, 11),
        D(2026, 8, 12),
    ]
    opening, awards = target.team_events.order_by("starts_at")
    assert (
        opening.name,
        opening.starts_at.date(),
        opening.grid_after,
        list(opening.leagues.all()),
    ) == (
        "Opening",
        D(2026, 8, 10),
        "restart",
        [],
    )
    assert (awards.starts_at.date(), list(awards.leagues.all())) == (D(2026, 8, 12), [sir])
    assert (sir.inspection_setup.category, sir.inspection_setup.robots_per_team) == (
        "infrared",
        2,
    )
    point = sir.inspection_points.get()
    assert (point.name, point.moment, point.active) == (
        "Before each match",
        "before_each",
        True,
    )
    # The point's checklist is the target's own copy, with its items; the source's is untouched.
    assert point.checklist.tournament == target
    assert point.checklist.template_key == "infrared" and point.checklist.items.exists()
    source_point = source.leagues.get(abbrev="SIR").inspection_points.get()
    assert source_point.checklist != point.checklist
    assert report.counts["inspection points"] == 1 and report.counts["checklists"] == 1
    interview = Interview.objects.get(league=sir)
    assert (interview.name, interview.interviewers_per_team) == ("Team talk", 3)
    assert (interview.template.name, interview.template.tournament) == ("Our interview", target)
    assert interview.review_blocks.count() == 2
    rescue = Field.objects.filter(tournament=target, group="rescue")
    assert list(rescue.values_list("name", flat=True)) == ["Arena 1"]
    assert report.counts["leagues"] == 2 and report.counts["fields"] == 1
    assert report.dropped == []


@pytest.mark.parametrize("on_missing", ["warn", "ignore"])
def test_the_copy_keeps_what_a_missing_inspection_means(source, on_missing):
    setup = source.leagues.get(abbrev="SIR").inspection_setup
    setup.on_missing = on_missing
    setup.save()
    target = _target()
    copy_setup(source, target)
    assert target.leagues.get(abbrev="SIR").inspection_setup.on_missing == on_missing


def test_a_block_of_several_leagues_keeps_all_of_them_in_the_copy(source):
    both = list(source.leagues.order_by("order"))
    make_event_block(
        tournament=source,
        name="Joint briefing",
        date=D(2025, 7, 2),
        starts_at=datetime.time(8),
        ends_at=datetime.time(8, 30),
        kind="blocked",
        grid_after="keep",
        leagues=both,
    )
    target = _target()
    copy_setup(source, target)
    copied = target.team_events.get(name="Joint briefing")
    assert sorted(copied.leagues.values_list("abbrev", flat=True)) == sorted(
        lg.abbrev for lg in both
    )
    assert set(copied.leagues.values_list("pk", flat=True)).isdisjoint(lg.pk for lg in both)


def test_nothing_personal_or_recorded_is_copied(source):
    target = _target()
    copy_setup(source, target)
    assert not Team.objects.filter(league__tournament=target).exists()
    assert not target.referees.exists()
    assert not target.people.exists()
    assert not target.roles.filter(assignments__isnull=False).exists()
    assert not target.memberships.exists()
    assert not target.leagues.filter(stages__matches__isnull=False).exists()
    assert not InterviewAssignment.objects.filter(interview__league__tournament=target).exists()
    assert not InterviewScore.objects.filter(interview__league__tournament=target).exists()
    # The source is untouched.
    assert source.leagues.count() == 2 and source.referees.count() == 1


def test_days_beyond_the_new_tournament_are_dropped_and_reported(source):
    target = TournamentFactory(slug="short", start_date=D(2026, 8, 10), end_date=D(2026, 8, 11))
    report = copy_setup(source, target)
    assert target.team_events.count() == 1  # day 3's awards block is gone
    assert target.fields.get(group="soccer").availability.count() == 2
    assert any("calendar item block" in d for d in report.dropped)
    assert any("field window" in d for d in report.dropped)
    assert "Not copied" in report.summary()


def test_a_rescue_league_is_provisioned_and_keeps_its_ranking_settings():
    src = TournamentFactory(start_date=D(2025, 7, 1), end_date=D(2025, 7, 2))
    league = LeagueFactory(tournament=src, league_type="rescue", abbrev="LINE", name="Rescue Line")
    from rescue.league_provisioning import provision_rescue_league

    provision_rescue_league(league, "line")
    main = league.stages.get(name="Main competition")
    RescueRankingConfig.objects.create(stage=main, count_mode="mean", best_n=7)
    RescuePublishing.objects.create(league=league, score_display="normalized", rerun_rule="last")
    target = TournamentFactory(start_date=D(2026, 8, 10), end_date=D(2026, 8, 11))
    copy_setup(src, target)
    copy = target.leagues.get()
    assert RescueLeagueConfig.objects.get(league=copy).subleague == "line"
    assert sorted(copy.stages.values_list("name", flat=True)) == ["Main competition"]
    ranking = copy.stages.get(name="Main competition").rescue_ranking_config
    assert (ranking.best_n, ranking.count_mode) == (7, "mean")
    publishing = RescuePublishing.objects.get(league=copy)
    assert (publishing.score_display, publishing.rerun_rule) == ("normalized", "last")


def test_the_ranking_settings_of_every_league_are_copied_with_their_stage_weights():
    from documents.models import RankingSettings
    from rescue.league_provisioning import provision_rescue_league

    src = TournamentFactory(start_date=D(2025, 7, 1), end_date=D(2025, 7, 2))
    rescue = LeagueFactory(tournament=src, league_type="rescue", abbrev="LINE", name="Rescue Line")
    provision_rescue_league(rescue, "line")
    main = rescue.stages.get(name="Main competition")
    challenge = StageFactory(
        league=rescue,
        name="Technical Challenge",
        league_app="rescue",
        stage_type="technical_challenge",
        order=2,
    )
    RankingSettings.objects.create(
        league=rescue,
        documents_mode="sum",
        normalize_to_best=True,
        overall={f"stage:{main.pk}": "50", f"stage:{challenge.pk}": "30", "documents": "20"},
    )
    soccer = LeagueFactory(tournament=src, league_type="soccer", abbrev="SOC", name="Soccer")
    RankingSettings.objects.create(league=soccer, overall={"documents": "9", "interview": "4"})
    src.award_scoring = {"top_points": [10, 8], "base": 20, "overrides": {"1": {"total": 3}}}
    src.save(update_fields=["award_scoring"])
    target = TournamentFactory(start_date=D(2026, 8, 10), end_date=D(2026, 8, 11))
    copy_setup(src, target)
    copy = target.leagues.get(abbrev="LINE")
    settings = RankingSettings.objects.get(league=copy)
    assert (settings.documents_mode, settings.normalize_to_best) == ("sum", True)
    new_main = copy.stages.get(name="Main competition")
    new_challenge = copy.stages.get(name="Technical Challenge")
    # The stage weights follow the stages to their copies.
    assert settings.overall == {
        f"stage:{new_main.pk}": "50",
        f"stage:{new_challenge.pk}": "30",
        "documents": "20",
    }
    assert RankingSettings.objects.get(league__tournament=target, league__abbrev="SOC").overall == {
        "documents": "9",
        "interview": "4",
    }
    target.refresh_from_db()
    # Table 1 is a setting; a hand override belongs to a team and stays behind.
    assert target.award_scoring == {"top_points": [10, 8], "base": 20}


def test_the_saved_mail_texts_are_copied_but_other_templates_are_not(source):
    from core.mail.models import MailTemplate

    MailTemplate.objects.create(
        tournament=source,
        name="Reminder",
        subject="Reminder",
        html_body="<p>x</p>",
        purpose="handin_reminder",
    )
    MailTemplate.objects.create(
        tournament=source, name="Ordinary", subject="s", html_body="<p>y</p>"
    )
    target = _target()
    report = copy_setup(source, target)
    copied = MailTemplate.objects.filter(tournament=target)
    assert {t.purpose: t.subject for t in copied} == {"handin_reminder": "Reminder"}
    assert "1 message text" in report.summary()
    assert MailTemplate.objects.filter(tournament=source).count() == 2


def test_the_own_privacy_notice_is_copied_as_the_new_tournaments_own_text(source):
    from core.people.consent import current_notice, own_text, save_notice

    save_notice(source, "First words.", by=None)
    save_notice(source, "Latest words.", by=None)
    target = _target()
    report = copy_setup(source, target)
    notice = current_notice(target)
    assert (notice.tournament, notice.body) == (target, "Latest words.")
    assert "1 privacy notice" in report.summary()
    assert own_text(source) == "Latest words."


def test_a_source_on_the_sites_notice_leaves_the_copy_on_it(source):
    from core.people.consent import own_text

    copy_setup(source, target := _target())
    assert own_text(target) == ""


def test_every_copied_row_reaches_the_audit_log(source):
    target = _target()
    last = LogEntry.objects.latest("pk").pk
    copy_setup(source, target)
    entries = LogEntry.objects.filter(pk__gt=last)
    assert {e.additional_data.get("tournament_id") for e in entries} == {target.pk}
    labels = {e.content_type.model for e in entries if e.action == LogEntry.Action.CREATE}
    assert {
        "league",
        "stage",
        "soccerstageconfig",
        "field",
        "fieldavailability",
        "teamevent",
    } <= labels


# --- from the create form --------------------------------------------------------


def _payload(region, **extra):
    return {
        "name": "This Year",
        "slug": "this-year",
        "region": region,
        "start_date": "2026-08-10",
        "end_date": "2026-08-12",
        "timezone": "Europe/Bratislava",
        "description": "",
        "start_from": "rcj-standard",
        **extra,
    }


def test_the_create_form_copies_from_a_tournament_the_user_runs(client, source):
    from core.tests.factories import RegionAdminFactory

    admin = RegionAdminFactory(region=source.region).user
    client.force_login(admin)
    page = client.get(reverse("core:tournament_create"))
    assert "last-year" in [slug for slug, _ in page.context["form"].fields["copy_from"].choices]
    response = client.post(
        reverse("core:tournament_create"), _payload(source.region, copy_from="last-year")
    )
    assert response["Location"] == "/t/this-year/leagues/select/"
    created = Tournament.objects.get(slug="this-year")
    assert created.setup_template == "copy:last-year"  # the copy replaced the template
    assert created.leagues.count() == 2
    assert not created.referees.exists()
    assert created.memberships.filter(user=admin).exists()  # the creator is host, as always


def test_a_created_tournament_has_the_builtin_roles_and_the_ticked_defaults(client):
    from core.tests.factories import RegionAdminFactory

    client.force_login(RegionAdminFactory(region="germany").user)
    response = client.post(
        reverse("core:tournament_create"),
        _payload("germany", default_roles=["rescue.judge", "soccer.inspector"]),
    )
    assert response.status_code == 302
    created = Tournament.objects.get(slug="this-year")
    permission_roles = created.roles.exclude(permission="")
    assert sorted(permission_roles.values_list("permission", flat=True)) == sorted(ROLES)
    assert list(created.roles.filter(is_referee=True).values_list("name", "permission")) == [
        ("Soccer: Referee", "")
    ]
    assert set(created.default_roles.values_list("permission", flat=True)) == {
        "rescue.judge",
        "soccer.inspector",
    }


def test_the_create_form_copies_the_role_list_without_its_holders(client, source):
    from core.tests.factories import RegionAdminFactory

    sir = source.leagues.get(abbrev="SIR")
    judge = Role.objects.create(
        tournament=source, league=sir, sport="soccer", name="Field judge", position=2
    )
    desk = Role.objects.create(tournament=source, name="Desk")
    source.default_roles.add(desk)
    RoleAssignment.objects.create(person=PersonFactory(tournament=source), role=judge)
    client.force_login(RegionAdminFactory(region=source.region).user)
    client.post(
        reverse("core:tournament_create"),
        _payload(source.region, copy_from="last-year", default_roles=["rescue.judge"]),
    )
    created = Tournament.objects.get(slug="this-year")
    copied = created.roles.get(name="Field judge")
    assert (copied.league.abbrev, copied.league.tournament_id) == ("SIR", created.pk)
    assert (copied.sport, copied.position, copied.permission) == ("soccer", 2, "")
    # Copied roles bring their default mark; the built-in ones keep the create form's choice.
    assert {role.name for role in created.default_roles.filter(permission="")} == {"Desk"}
    assert set(
        created.default_roles.exclude(permission="").values_list("permission", flat=True)
    ) == {"rescue.judge"}
    assert created.roles.filter(is_referee=True).count() == 1
    assert created.roles.exclude(permission="").count() == len(ROLES)
    assert not RoleAssignment.objects.filter(role__tournament=created).exists()


def test_the_create_form_copies_the_qualifications_and_requirements_but_no_values(client, source):
    from core.tests.factories import RegionAdminFactory

    licence = Qualification.objects.create(
        tournament=source, name="Licence", kind="levels", levels=["Bronze", "Gold"]
    )
    judge = Role.objects.create(
        tournament=source, name="Field judge", description="Judges the runs."
    )
    referee = source.roles.get(is_referee=True, league=None)
    for role, qualification, minimum in [
        (judge, licence, "Gold"),
        (referee, source.qualifications.get(name="Age"), "16"),
    ]:
        RoleRequirement.objects.create(role=role, qualification=qualification, minimum=minimum)
    PersonQualification.objects.create(
        person=PersonFactory(tournament=source), qualification=licence, value="Gold"
    )
    client.force_login(RegionAdminFactory(region=source.region).user)
    client.post(reverse("core:tournament_create"), _payload(source.region, copy_from="last-year"))
    created = Tournament.objects.get(slug="this-year")
    copied = created.qualifications.get(name="Licence")
    assert (copied.kind, copied.levels) == ("levels", ["Bronze", "Gold"])
    assert created.qualifications.filter(person_field="").count() == 1
    asked = RoleRequirement.objects.filter(role__tournament=created)
    assert sorted(asked.values_list("role__name", "qualification__name", "minimum")) == [
        ("Field judge", "Licence", "Gold"),
        (referee.name, "Age", "16"),
    ]
    assert created.roles.get(name="Field judge").description == "Judges the runs."
    assert not PersonQualification.objects.filter(qualification__tournament=created).exists()


def test_a_renamed_builtin_role_is_not_copied_twice(client, source):
    from core.people.service import permission_role, referee_role
    from core.tests.factories import RegionAdminFactory

    for role, name in (
        (referee_role(source), "Soccer referee"),
        (permission_role(source, "soccer.inspector"), "Bot desk"),
    ):
        role.name = name
        role.save(update_fields=["name"])
    client.force_login(RegionAdminFactory(region=source.region).user)
    client.post(reverse("core:tournament_create"), _payload(source.region, copy_from="last-year"))
    created = Tournament.objects.get(slug="this-year")
    referee = created.roles.get(is_referee=True)
    assert (referee.name, referee.permission) == ("Soccer: Referee", "")
    assert created.roles.exclude(permission="").count() == len(ROLES)
    assert not created.roles.filter(name__in=["Soccer referee", "Bot desk"]).exists()


def test_a_tournament_the_user_does_not_run_cannot_be_copied(client, source, tournament):
    from core.tests.factories import RegionAdminFactory

    other = RegionAdminFactory(region="germany").user
    client.force_login(other)
    assert source.region != "germany"
    page = client.get(reverse("core:tournament_create"))
    assert "last-year" not in [slug for slug, _ in page.context["form"].fields["copy_from"].choices]
    response = client.post(
        reverse("core:tournament_create"), _payload("germany", copy_from="last-year")
    )
    assert response.status_code == 400
    assert not Tournament.objects.filter(slug="this-year").exists()


def test_an_archived_source_can_be_copied(client, source):
    from core.tests.factories import RegionAdminFactory

    source.is_archived = True
    source.save()
    client.force_login(RegionAdminFactory(region=source.region).user)
    response = client.post(
        reverse("core:tournament_create"), _payload(source.region, copy_from="last-year")
    )
    assert response.status_code == 302
    assert Tournament.objects.get(slug="this-year").leagues.count() == 2
    source.refresh_from_db()
    assert source.is_archived


def test_a_rescue_tournament_made_from_the_catalog_is_copied_whole():
    """Q3: leagues, stages, subleague, ranking, rounds and fields of a catalog Rescue league."""
    from core.league_catalog import BY_KEY
    from core.setup.leagues import create_catalog_leagues

    src = TournamentFactory(start_date=D(2025, 7, 1), end_date=D(2025, 7, 2))
    maze, line = create_catalog_leagues(src, [BY_KEY["rescue_maze_entry"], BY_KEY["rescue_line"]])
    RescueRankingConfig.objects.create(
        stage=maze.stages.get(name="Main competition"), count_mode="mean", best_n=3
    )
    RescueRoundFactory(stage=maze.stages.get(name="Main competition"), name="Round 1")
    RescueRoundFactory(stage=line.stages.get(name="Main competition"), name="Round 1")
    RescueRoundFactory(stage=line.stages.get(name="Main competition"), name="Round 2")
    RescueFieldFactory(tournament=src, name="Arena A")
    target = TournamentFactory(start_date=D(2026, 8, 10), end_date=D(2026, 8, 11))
    report = copy_setup(src, target)
    copies = {lg.abbrev: lg for lg in target.leagues.all()}
    assert set(copies) == {"RME", "RL"}
    assert [lg.pk for lg in copies.values()] != [maze.pk, line.pk]
    assert copies["RME"].catalog_key == "rescue_maze_entry"
    assert copies["RME"].rescue_config.subleague == "maze_entry"
    assert copies["RL"].rescue_config.subleague == "line"
    for copy in copies.values():
        assert sorted(copy.stages.values_list("name", flat=True)) == ["Main competition"]
    ranking = copies["RME"].stages.get(name="Main competition").rescue_ranking_config
    assert ranking.best_n == 3
    assert {
        (r.stage.league.abbrev, r.name)
        for r in RescueRound.objects.filter(stage__league__tournament=target)
    } == {("RME", "Round 1"), ("RL", "Round 1"), ("RL", "Round 2")}
    assert report.counts["rescue rounds"] == 3
    assert Field.objects.filter(tournament=target, name="Arena A", group="rescue").exists()
    assert report.counts["leagues"] == 2
    # The copy is its own: the source keeps its league, stages and config.
    assert RescueLeagueConfig.objects.filter(league__tournament=src).count() == 2
    assert Stage.objects.filter(league__tournament=src).count() == 2


def test_setup_template_holds_a_copy_of_the_longest_slug():
    # V5-16: "copy:<slug>" with a 200-character slug must fit (Postgres enforces the length).
    from core.models import Tournament

    longest = len("copy:") + Tournament._meta.get_field("slug").max_length
    assert Tournament._meta.get_field("setup_template").max_length >= longest


def test_the_group_phase_counts_follow_the_copied_stages(source):
    # V5-18: the wizard's series memory is keyed by stage id; the copy has new ids.
    from core.setup import wizard

    swiss = source.leagues.get(abbrev="SIR").stages.get(name="Swiss")
    finals = source.leagues.get(abbrev="SIR").stages.get(name="Finals")
    wizard.save_series_meta(
        source, {str(swiss.pk): {"groups": 3}, str(finals.pk): {"intake": "group_top", "k": 2}}
    )
    target = _target()
    copy_setup(source, target)
    wizard.enable(target, steps={"basics": wizard.DONE})  # what creating a tournament does next
    target.refresh_from_db()
    new_swiss = target.leagues.get(abbrev="SIR").stages.get(name="Swiss")
    new_finals = target.leagues.get(abbrev="SIR").stages.get(name="Finals")
    assert wizard.series_meta(target) == {
        str(new_swiss.pk): {"groups": 3},
        str(new_finals.pk): {"intake": "group_top", "k": 2},
    }


def test_copy_setup_copies_checklists_points_settings_not_results(source, tmp_path, settings):
    from inspection.models import (
        ChecklistTemplate,
        Inspection,
        InspectionCondition,
        InspectionPoint,
        LeagueInspection,
        Photo,
        Robot,
    )
    from inspection.tests.factories import (
        ChecklistTemplateFactory,
        InspectionFactory,
        PhotoFactory,
    )

    settings.MEDIA_ROOT = tmp_path
    sir = source.leagues.get(abbrev="SIR")
    rescue = LeagueFactory(tournament=source, name="Rescue Line", abbrev="RL", order=3)
    site_row = ChecklistTemplateFactory(tournament=None, name="Site line", sport="rescue")
    line = ChecklistTemplateFactory(
        tournament=source, name="Line checklist", sport="rescue", source=site_row
    )
    line.items.create(key="weight", label="Weight", kind="number", position=1)
    LeagueInspectionFactory(league=rescue, robots_per_team=1, on_missing="ignore", mode=None)
    InspectionPoint.objects.create(league=rescue, name="Check-in", moment="once", checklist=line)
    InspectionPoint.objects.create(
        league=rescue, name="Retired", moment="once", checklist=line, active=False
    )
    robot = Robot.objects.create(team=TeamFactory(league=sir), number=1)
    InspectionFactory(robot=robot, point=InspectionPoint.objects.get(league=sir))
    PhotoFactory(robot=robot)

    target = _target()
    report = copy_setup(source, target)

    new_rescue = target.leagues.get(abbrev="RL")
    assert new_rescue.pk != rescue.pk
    profile = LeagueInspection.objects.get(league=new_rescue)
    assert (profile.robots_per_team, profile.on_missing) == (1, "ignore")
    point = InspectionPoint.objects.get(league=new_rescue)  # the inactive one is not copied
    assert point.name == "Check-in"
    checklist = point.checklist
    assert checklist.pk != line.pk and checklist.tournament == target
    assert checklist.source == site_row  # still points at the site row, not at the old copy
    assert list(checklist.items.values_list("label", flat=True)) == ["Weight"]
    assert checklist.versions.count() == 0
    assert ChecklistTemplate.objects.filter(tournament=target).count() == 2
    assert report.counts["inspection points"] == 2 and report.counts["checklists"] == 2
    # Never results.
    for model in (Robot, Inspection, InspectionCondition, Photo):
        assert not model.objects.filter(
            **{
                Robot: {"team__league__tournament": target},
                Inspection: {"robot__team__league__tournament": target},
                InspectionCondition: {"inspection__robot__team__league__tournament": target},
                Photo: {"tournament": target},
            }[model]
        ).exists()


def test_leagues_sharing_a_checklist_share_its_copy_with_slots_and_library_link():
    from inspection.checklists import add_item, seed_checklist
    from inspection.models import ChecklistTemplate, InspectionPoint
    from inspection.tests.factories import InspectionPointFactory

    source = TournamentFactory(
        slug="shared-source", start_date=D(2025, 7, 1), end_date=D(2025, 7, 1)
    )
    one = LeagueFactory(tournament=source, abbrev="ONE", name="League One", order=1)
    two = LeagueFactory(tournament=source, abbrev="TWO", name="League Two", order=2)
    shared = seed_checklist(source, "infrared", "Shared rules")
    shared.photo_slots = [{"key": "top", "label": "Top", "required": True}]
    shared.team_photo = True
    shared.save(update_fields=["photo_slots", "team_photo"])
    add_item(shared, label="Extra tape check", kind="bool")
    shared.current_version()
    add_item(shared, label="Second extra check", kind="bool")
    source_versions = list(shared.versions.order_by("number").values_list("number", "content_hash"))
    assert len(source_versions) == 1
    for league in (one, two):
        LeagueInspectionFactory(league=league, mode=None)
    InspectionPointFactory(league=one, checklist=shared, name="Check-in", order=0)
    InspectionPointFactory(league=one, checklist=shared, name="Repairs", order=1)
    InspectionPointFactory(league=two, checklist=shared, name="Check-in", order=0)
    source_content = shared.content()

    target = _target()
    report = copy_setup(source, target)

    (copy,) = ChecklistTemplate.objects.filter(tournament=target)  # one shared checklist: one copy
    assert report.counts["checklists"] == 1 and report.counts["inspection points"] == 3
    copied_points = InspectionPoint.objects.filter(league__tournament=target)
    assert copied_points.count() == 3
    assert {point.checklist_id for point in copied_points} == {copy.pk}
    assert copy.pk != shared.pk
    assert copy.photo_slots == [{"key": "top", "label": "Top", "required": True}]
    assert copy.team_photo is True
    assert copy.template_key == shared.template_key == "infrared"
    assert copy.source_id == shared.source_id
    assert copy.content() == source_content
    # The copy starts a version history of its own; the source's is untouched.
    assert copy.versions.count() == 0
    assert copy.current_version().number == 1
    assert list(shared.versions.order_by("number").values_list("number", "content_hash")) == (
        source_versions
    )
    shared.refresh_from_db()
    assert shared.tournament == source and shared.content() == source_content
    assert InspectionPoint.objects.filter(league__tournament=source, checklist=shared).count() == 3
