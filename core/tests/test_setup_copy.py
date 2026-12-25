"""Copy a tournament's setup into a new one (#310 W7)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.forms import model_to_dict
from django.urls import reverse
from django.utils import timezone

from core.fields import types as field_types
from core.forms.league import LeagueForm
from core.models import (
    Field,
    FieldType,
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
from core.teams.schedule import team_schedule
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
    RescueRun,
)
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory, RescueRunFactory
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
from tests.world import module_world

pytestmark = pytest.mark.django_db

D = datetime.date


def build_source():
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
    schedule.referees_per_match_max = 4
    schedule.rest_threshold_minutes = 60
    schedule.transition_minutes = 5
    schedule.conflict_rule_recorded = False
    schedule.conflict_rule_organization = False
    schedule.conflict_rule_region = False
    schedule.rest_suggest_candidates = False
    schedule.rest_spread_evenly = False
    schedule.rest_prefer_low_stakes = True
    schedule.autoplace_enabled = False
    schedule.last_match_number = 17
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


world = module_world(build_source)


@pytest.fixture
def source(world):
    return world


def _target(**kw):
    return TournamentFactory(
        name="This Year", slug="this-year", start_date=D(2026, 8, 10), end_date=D(2026, 8, 12), **kw
    )


def test_the_setup_is_copied_and_remapped(source):
    """One copy of a full setup, checked facet by facet; the module's world makes the source once,
    and the copy of its many rows takes a second."""
    from core.mail.models import MailTemplate
    from core.people.consent import current_notice, own_text, save_notice
    from core.setup import wizard

    # A target of two days drops what lies beyond; a source on the site's notice leaves the copy on it.
    short = TournamentFactory(slug="short", start_date=D(2026, 8, 10), end_date=D(2026, 8, 11))
    short_report = copy_setup(source, short)
    assert short.team_events.count() == 1, "day 3's awards block is gone"
    assert short.fields.get(group="soccer").availability.count() == 2
    assert any("calendar item block" in d for d in short_report.dropped)
    assert any("field window" in d for d in short_report.dropped)
    assert "Not copied" in short_report.summary()
    assert own_text(short) == ""

    # What the copy must also carry: a missing-inspection rule, a block over both leagues, the
    # saved mail texts (not the other templates), the own privacy notice, the group-phase memory.
    sir_src = source.leagues.get(abbrev="SIR")
    sir_src.inspection_setup.on_missing = "warn"
    sir_src.inspection_setup.save()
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
    make_event_block(
        tournament=source,
        name="Called off",
        date=D(2025, 7, 2),
        starts_at=datetime.time(12),
        ends_at=datetime.time(13),
        kind="blocked",
        status="cancelled",
    )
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
    save_notice(source, "First words.", by=None)
    save_notice(source, "Latest words.", by=None)
    # Field types: removed seeds stay removed, a renamed one and a custom one come over.
    source.field_types.filter(code__in=["line", "maze"]).delete()
    renamed = source.field_types.get(code="1v1")
    renamed.name, renamed.order = "Small arena", 30
    renamed.save()
    FieldType.objects.create(tournament=source, code="precision", name="Precision arena", order=5)
    swiss_src, finals_src = sir_src.stages.order_by("order")
    wizard.save_series_meta(
        source,
        {str(swiss_src.pk): {"groups": 3}, str(finals_src.pk): {"intake": "group_top", "k": 2}},
    )

    published = source.leagues.first()
    published.final_ranking_published_at = timezone.now()
    published.final_ranking_published_places = {"stage": 1, "places": {"1": 1}}
    published.document_deadline = timezone.now()
    published.document_deadline_zone = "aoe"
    published.save()

    target = _target()
    last = LogEntry.objects.latest("pk").pk
    report = copy_setup(source, target)
    entries = LogEntry.objects.filter(pk__gt=last)
    target.refresh_from_db()
    assert target.setup_template == "copy:last-year"
    assert (target.day_starts_at, target.day_ends_at) == (datetime.time(9), datetime.time(18))
    # Every schedule setting comes along, the match numbers already given out do not.
    own = ("id", "tournament", "last_match_number")
    assert model_to_dict(target.schedule_template, exclude=own) == model_to_dict(
        source.schedule_template, exclude=own
    )
    assert target.schedule_template.last_match_number == 0
    sir, sv = target.leagues.order_by("order")
    assert (sir.abbrev, sir.catalog_key, sir.table_type, sir.day_starts_at) == (
        "SIR",
        "soccer_infrared",
        "2v2",
        datetime.time(10),
    )
    assert sv.abbrev == "SV" and sir.pk != sir_src.pk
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
    events = {e.name: e for e in target.team_events.all()}
    opening, awards, joint = events["Opening"], events["Awards"], events["Joint briefing"]
    assert (opening.starts_at.date(), opening.grid_after, list(opening.leagues.all())) == (
        D(2026, 8, 10),
        "restart",
        [],
    )
    assert (awards.starts_at.date(), list(awards.leagues.all())) == (D(2026, 8, 12), [sir])
    assert sorted(joint.leagues.values_list("abbrev", flat=True)) == ["SIR", "SV"]
    assert set(joint.leagues.values_list("pk", flat=True)).isdisjoint(lg.pk for lg in both)
    assert (sir.inspection_setup.category, sir.inspection_setup.robots_per_team) == (
        "infrared",
        2,
    )
    assert sir.inspection_setup.on_missing == "warn"
    point = sir.inspection_points.get()
    assert (point.name, point.moment, point.active) == (
        "Before each match",
        "before_each",
        True,
    )
    # The point's checklist is the target's own copy, with its items; the source's is untouched.
    assert point.checklist.tournament == target
    assert point.checklist.template_key == "infrared" and point.checklist.items.exists()
    source_point = sir_src.inspection_points.get()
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
    assert list(target.field_types.values_list("code", "name", "order")) == list(
        source.field_types.values_list("code", "name", "order")
    )
    assert {"precision", "1v1"} <= set(target.field_types.values_list("code", flat=True))
    assert not target.field_types.filter(code__in=["line", "maze"]).exists()
    assert field_types.label_for(table) == source.field_types.get(code="2v2").name
    form = LeagueForm(instance=sir, tournament=target)
    assert ("precision", "Precision arena") in list(form.fields["table_type"].choices)
    assert report.counts["field types"] == source.field_types.count()
    copied_mail = MailTemplate.objects.filter(tournament=target)
    assert {t.purpose: t.subject for t in copied_mail} == {"handin_reminder": "Reminder"}
    assert "1 message text" in report.summary()
    notice = current_notice(target)
    assert (notice.tournament, notice.body) == (target, "Latest words.")
    assert "1 privacy notice" in report.summary()
    wizard.enable(target, steps={"basics": wizard.DONE})  # what creating a tournament does next
    assert wizard.series_meta(target) == {  # keyed by the copy's new stage ids
        str(swiss.stage.pk): {"groups": 3},
        str(finals.stage.pk): {"intake": "group_top", "k": 2},
    }

    # Nothing personal or recorded is copied.
    assert not Team.objects.filter(league__tournament=target).exists()
    assert not target.referees.exists()
    assert not target.people.exists()
    assert not target.roles.filter(assignments__isnull=False).exists()
    assert not target.memberships.exists()
    assert not target.leagues.filter(stages__matches__isnull=False).exists()
    published = ("final_ranking_published_at", "final_ranking_published_places")
    assert list(target.leagues.values_list(*published)) == [(None, None)] * 2
    deadline = ("document_deadline", "document_deadline_zone")
    assert list(target.leagues.values_list(*deadline)) == [(None, "")] * 2
    assert not InterviewAssignment.objects.filter(interview__league__tournament=target).exists()
    assert not InterviewScore.objects.filter(interview__league__tournament=target).exists()
    # The source is untouched.
    assert source.leagues.count() == 2 and source.referees.count() == 1
    assert MailTemplate.objects.filter(tournament=source).count() == 2
    assert own_text(source) == "Latest words."

    # Every copied row reaches the audit log.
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


def test_a_rescue_tournament_made_from_the_catalog_is_copied_whole():
    """Q3: leagues, stages, subleague, ranking, publishing, rounds, fields and the library graph of
    a catalog Rescue league (not the graph the source's host edited)."""
    from core.league_catalog import BY_KEY
    from core.setup.leagues import create_catalog_leagues
    from documents.models import RankingSettings, ScoringGraph

    src = TournamentFactory(start_date=D(2025, 7, 1), end_date=D(2025, 7, 2))
    maze, line = create_catalog_leagues(src, [BY_KEY["rescue_maze_entry"], BY_KEY["rescue_line"]])
    RescueRankingConfig.objects.create(
        stage=maze.stages.get(name="Main competition"), count_mode="mean", best_n=3
    )
    RescueRankingConfig.objects.create(
        stage=line.stages.get(name="Main competition"), count_mode="mean", best_n=7
    )
    line_stage = line.stages.get(name="Main competition")
    RescuePublishing.objects.create(league=line, score_display="normalized", rerun_rule="last")
    RescueRoundFactory(stage=maze.stages.get(name="Main competition"), name="Round 1")
    round_one = RescueRoundFactory(stage=line_stage, name="Round 1")
    RescueRoundFactory(stage=line_stage, name="Round 2", slot_minutes=30)
    RescueRunFactory(stage=line_stage, team=TeamFactory(league=line), round=round_one)
    RescueFieldFactory(tournament=src, name="Arena A")
    own = RankingSettings.objects.get(league=line).scoring_graph
    own.name, own.definition["name"] = "Edited by the source's host", "Edited"
    own.save()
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
    ranking = copies["RL"].stages.get(name="Main competition").rescue_ranking_config
    assert (ranking.best_n, ranking.count_mode) == (7, "mean")
    publishing = RescuePublishing.objects.get(league=copies["RL"])
    assert (publishing.score_display, publishing.rerun_rule) == ("normalized", "last")
    assert {
        (r.stage.league.abbrev, r.name)
        for r in RescueRound.objects.filter(stage__league__tournament=target)
    } == {("RME", "Round 1"), ("RL", "Round 1"), ("RL", "Round 2")}
    assert report.counts["rescue rounds"] == 3
    assert not RescueRun.objects.filter(stage__league__tournament=target).exists()
    # Each round keeps its reservation length, and a run in the copy takes its round's length.
    copied_line = copies["RL"].stages.get(name="Main competition")
    assert dict(copied_line.rescue_rounds.values_list("name", "slot_minutes")) == {
        "Round 1": 12,
        "Round 2": 30,
    }
    copied_line.status = "open"
    copied_line.save()
    team = TeamFactory(league=copies["RL"])
    start = datetime.datetime.combine(target.start_date, datetime.time(10), datetime.UTC)
    for name, minutes in (("Round 1", 12), ("Round 2", 30)):
        run = RescueRunFactory(
            stage=copied_line,
            team=team,
            round=copied_line.rescue_rounds.get(name=name),
            start_time=start,
        )
        (appointment,) = [
            row
            for group in ("past", "upcoming", "unscheduled")
            for row in team_schedule(team).get(group, ())
            if row.key == f"run-{run.pk}"
        ]
        assert appointment.ends == start + datetime.timedelta(minutes=minutes), name
    assert Field.objects.filter(tournament=target, name="Arena A", group="rescue").exists()
    assert report.counts["leagues"] == 2
    assert not ScoringGraph.objects.filter(tournament=target, name=own.name).exists()
    graph = RankingSettings.objects.get(league=copies["RL"]).scoring_graph
    assert graph.tournament_id == target.pk and graph.source.tournament_id is None
    assert graph.source.league_kind == "rescue_line"
    # The copy is its own: the source keeps its league, stages and config.
    assert RescueLeagueConfig.objects.filter(league__tournament=src).count() == 2
    assert Stage.objects.filter(league__tournament=src).count() == 2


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


def test_the_create_form_copies_the_roles_and_qualifications_without_their_holders(client, source):
    """An archived source is offered and copied; the creator becomes host of the copy. Slow: it
    posts the create form, which builds a tournament with its built-in roles."""
    from core.people.service import permission_role, referee_role
    from core.tests.factories import RegionAdminFactory

    source.is_archived = True
    source.save()
    sir = source.leagues.get(abbrev="SIR")
    judge = Role.objects.create(
        tournament=source,
        league=sir,
        sport="soccer",
        name="Field judge",
        position=2,
        description="Judges the runs.",
    )
    desk = Role.objects.create(tournament=source, name="Desk")
    source.default_roles.add(desk)
    RoleAssignment.objects.create(person=PersonFactory(tournament=source), role=judge)
    licence = Qualification.objects.create(
        tournament=source, name="Licence", kind="levels", levels=["Bronze", "Gold"]
    )
    # A renamed built-in role is not copied twice: the copy has its own built-in ones.
    referee = referee_role(source)
    referee.name, referee.description = "Soccer referee", "Runs the matches."
    referee.save(update_fields=["name", "description"])
    inspector = permission_role(source, "soccer.inspector")
    inspector.name = "Bot desk"
    inspector.save(update_fields=["name"])
    for role, qualification, minimum in [
        (judge, licence, "Gold"),
        (referee, source.qualifications.get(name="Age"), "16"),
    ]:
        RoleRequirement.objects.create(role=role, qualification=qualification, minimum=minimum)
    PersonQualification.objects.create(
        person=PersonFactory(tournament=source), qualification=licence, value="Gold"
    )

    admin = RegionAdminFactory(region=source.region).user
    client.force_login(admin)
    page = client.get(reverse("core:tournament_create"))
    assert "last-year" in [slug for slug, _ in page.context["form"].fields["copy_from"].choices]
    response = client.post(
        reverse("core:tournament_create"),
        _payload(source.region, copy_from="last-year", default_roles=["rescue.judge"]),
    )
    assert response["Location"] == "/t/this-year/leagues/select/"
    created = Tournament.objects.get(slug="this-year")
    assert created.setup_template == "copy:last-year"  # the copy replaced the template
    assert created.leagues.count() == 2
    assert not created.referees.exists()
    assert created.memberships.filter(user=admin).exists()  # the creator is host, as always
    source.refresh_from_db()
    assert source.is_archived

    copied = created.roles.get(name="Field judge")
    assert (copied.league.abbrev, copied.league.tournament_id) == ("SIR", created.pk)
    assert (copied.sport, copied.position, copied.permission) == ("soccer", 2, "")
    assert copied.description == "Judges the runs."
    # Copied roles bring their default mark; the built-in ones keep the create form's choice.
    assert {role.name for role in created.default_roles.filter(permission="")} == {"Desk"}
    assert set(
        created.default_roles.exclude(permission="").values_list("permission", flat=True)
    ) == {"rescue.judge"}
    assert created.roles.exclude(permission="").count() == len(ROLES)
    new_referee = created.roles.get(is_referee=True)
    assert (new_referee.name, new_referee.permission) == ("Soccer: Referee", "")
    assert new_referee.description == "Runs the matches."
    assert not created.roles.filter(name__in=["Soccer referee", "Bot desk"]).exists()
    assert not RoleAssignment.objects.filter(role__tournament=created).exists()
    copied_licence = created.qualifications.get(name="Licence")
    assert (copied_licence.kind, copied_licence.levels) == ("levels", ["Bronze", "Gold"])
    assert created.qualifications.filter(person_field="").count() == 1
    asked = RoleRequirement.objects.filter(role__tournament=created)
    assert sorted(asked.values_list("role__name", "qualification__name", "minimum")) == [
        ("Field judge", "Licence", "Gold"),
        ("Soccer: Referee", "Age", "16"),
    ]
    assert not PersonQualification.objects.filter(qualification__tournament=created).exists()
    # A tournament the user does not run is not offered and cannot be copied.
    assert source.region != "germany"
    client.force_login(RegionAdminFactory(region="germany").user)
    page = client.get(reverse("core:tournament_create"))
    assert "last-year" not in [slug for slug, _ in page.context["form"].fields["copy_from"].choices]
    response = client.post(
        reverse("core:tournament_create"), _payload("germany", slug="other", copy_from="last-year")
    )
    assert response.status_code == 400
    assert not Tournament.objects.filter(slug="other").exists()


@pytest.mark.sweep
def test_setup_template_holds_a_copy_of_the_longest_slug():
    # V5-16: "copy:<slug>" with a 200-character slug must fit (Postgres enforces the length).
    from core.models import Tournament

    longest = len("copy:") + Tournament._meta.get_field("slug").max_length
    assert Tournament._meta.get_field("setup_template").max_length >= longest


def test_copy_setup_copies_checklists_points_settings_not_results(source, tmp_path, settings):
    """Slow: copies a source with checklists, inspection points, robots and photos."""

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


@pytest.mark.sweep
def test_leagues_sharing_a_checklist_share_its_copy_with_slots_and_library_link():
    """Slow: seeds a checklist with versions and three points, then copies it."""

    from inspection.checklists import seed_checklist
    from inspection.models import ChecklistTemplate, InspectionPoint
    from inspection.tests.factories import ChecklistItemFactory, InspectionPointFactory

    source = TournamentFactory(
        slug="shared-source", start_date=D(2025, 7, 1), end_date=D(2025, 7, 1)
    )
    one = LeagueFactory(tournament=source, abbrev="ONE", name="League One", order=1)
    two = LeagueFactory(tournament=source, abbrev="TWO", name="League Two", order=2)
    shared = seed_checklist(source, "infrared", "Shared rules")
    shared.photo_slots = [{"key": "top", "label": "Top", "required": True}]
    shared.team_photo = True
    shared.save(update_fields=["photo_slots", "team_photo"])
    ChecklistItemFactory(checklist=shared, label="Extra tape check")
    shared.current_version()
    ChecklistItemFactory(checklist=shared, label="Second extra check")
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
