import datetime as dt
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageEntry
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match
from soccer.stages.run_state import get_stage_run_state
from soccer.stages.sections import _se_round_label
from soccer.tests.factories import (
    FieldAvailabilityFactory,
    MatchFactory,
    MatchRefereeFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    SoccerStageConfigFactory,
    make_swiss_stage_with_completed_round_1,
)
from soccer.views.progress import SCORE_SEPARATOR
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

COLUMNS = ["Match", "Teams", "Status / result", "Time", "Field", "Referees", "Action"]


def progress_url(stage):
    league = stage.league
    return reverse(
        "soccer:stage_progress",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def get_html(client, stage):
    response = client.get(progress_url(stage))
    assert response.status_code == 200
    return response.content.decode()


def make_stage(league, stage_type):
    return StageFactory(league=league, stage_type=stage_type)


def reported(stage, status, **kwargs):
    """A terminal match carrying the result fields its status's invariants require."""
    fields = {"stage": stage, "status": status}
    if status == Match.Status.COMPLETED:
        fields.update(home_goals=3, away_goals=0)
    elif status == Match.Status.WITHDRAWN_FORFEIT:
        points_win = stage.league.tournament.points_win
        fields.update(home_goals=0, away_goals=0, home_points=points_win, away_points=0)
    if status != Match.Status.CANCELLED:
        fields.update(reported_by=UserFactory(), reported_at=timezone.now())
    return MatchFactory(**{**fields, **kwargs})


def cell(html, label):
    """Whitespace-normalised text of the first ``<td data-label=label>``."""
    found = re.search(rf'<td\b[^>]*data-label="{re.escape(label)}"[^>]*>([\s\S]*?)</td>', html)
    assert found, label
    return " ".join(re.sub(r"<[^>]+>", " ", found.group(1)).split())


def facet_stage_under_another_league_404s(scorer_client, tournament, stage):
    other = LeagueFactory(tournament=tournament)
    url = reverse(
        "soccer:stage_progress",
        kwargs={"slug": tournament.slug, "abbrev": other.abbrev, "pk": stage.pk},
    )
    assert scorer_client.get(url).status_code == 404


def facet_header_counts_skip_byes_and_treat_cancelled_as_reported(scorer_client, stage):
    reported(stage, Match.Status.COMPLETED, group=1)
    reported(stage, Match.Status.CANCELLED, group=1)
    reported(stage, Match.Status.WITHDRAWN_FORFEIT, group=1)
    MatchFactory(stage=stage, status=Match.Status.SCHEDULED, group=1)
    MatchFactory(stage=stage, is_bye=True, away_team=None, group=1)
    html = get_html(scorer_client, stage)
    assert "3 of 4 matches reported" in html
    assert "1 outstanding" in html


def facet_header_counts_leave_out_swiss_rounds_planned_ahead(host_client, league):
    """Rounds planned ahead and not paired yet are not matches to report (B-021)."""
    stage = make_stage(league, STAGE_TYPE_SWISS)
    round1 = stage.stage_rounds.create(index=1, paired_at=timezone.now())
    round2 = stage.stage_rounds.create(index=2, paired_at=None)
    reported(stage, Match.Status.COMPLETED, stage_round=round1, sequence=1)
    MatchFactory(stage=stage, status=Match.Status.SCHEDULED, stage_round=round1, sequence=2)
    for sequence in (3, 4):
        Match.objects.create(
            stage=stage,
            stage_round=round2,
            sequence=sequence,
            home_placeholder="Round 2 pairing",
            away_placeholder="Round 2 pairing",
        )
    html = get_html(host_client, stage)
    assert "1 of 2 matches reported" in html
    assert "1 outstanding" in html
    # The planned rows stay in the list.
    assert html.count("Round 2 pairing") >= 4


def facet_a_round_reported_in_full_is_complete_despite_rounds_planned_ahead(league):
    stage = make_stage(league, STAGE_TYPE_SWISS)
    round1 = stage.stage_rounds.create(index=1, paired_at=timezone.now())
    round2 = stage.stage_rounds.create(index=2, paired_at=None)
    reported(stage, Match.Status.COMPLETED, stage_round=round1, sequence=1)
    Match.objects.create(stage=stage, stage_round=round2, sequence=2)

    state = get_stage_run_state(stage)

    assert (state.total, state.blocking_count) == (1, 0)
    assert state.is_complete


def facet_round_robin_sections_by_group_then_sequence(scorer_client, stage):
    MatchFactory(stage=stage, group=2, sequence=1, code="RR-G2")
    MatchFactory(stage=stage, group=1, sequence=3, code="RR-C")
    MatchFactory(stage=stage, group=1, sequence=2, code="RR-A")
    html = get_html(scorer_client, stage)
    assert html.index("Group 1") < html.index("RR-A") < html.index("RR-C")
    assert html.index("RR-C") < html.index("Group 2") < html.index("RR-G2")


def facet_swiss_sections_by_round(scorer_client, league):
    stage = make_stage(league, STAGE_TYPE_SWISS)
    round1 = stage.stage_rounds.create(index=1, paired_at=timezone.now())
    round2 = stage.stage_rounds.create(index=2, paired_at=timezone.now())
    MatchFactory(stage=stage, stage_round=round2, sequence=1, code="R2-A")
    MatchFactory(stage=stage, stage_round=round1, sequence=2, code="R1-A")
    html = get_html(scorer_client, stage)
    assert html.index("Round 1") < html.index("R1-A") < html.index("Round 2")
    assert html.index("Round 2") < html.index("R2-A")


def facet_swiss_match_without_round_renders_in_fallback_section(scorer_client, stage):
    MatchFactory(stage=stage, group=1, sequence=1, code="RR-A")
    with unlogged_writes("test data: change the stage type"):
        Stage.objects.filter(pk=stage.pk).update(stage_type=STAGE_TYPE_SWISS)
    html = get_html(scorer_client, stage)
    assert html.index("Unscheduled round") < html.index("RR-A")


def facet_single_elim_sections_follow_bracket_order(scorer_client, league):
    stage = make_stage(league, STAGE_TYPE_SINGLE_ELIM)
    for sequence, suffix in enumerate(["R16:1", "QF1", "QF2", "SF1", "3RD", "F"]):
        MatchFactory(stage=stage, sequence=sequence, code=f"SOC#2:{suffix}")
    html = get_html(scorer_client, stage)
    labels = ["Round of 16", "Quarter-finals", "Semi-finals", "Third place", "Final"]
    positions = [html.index(f"<span>{label}</span>") for label in labels]
    assert positions == sorted(positions)


def facet_se_round_label(code, label):
    assert _se_round_label(code) == label


def facet_time_cell_names_the_tournament_zone(scorer_client, tournament, stage):
    tournament.timezone = "Europe/Bratislava"
    tournament.save(update_fields=["timezone"])
    MatchFactory(stage=stage, scheduled_start=dt.datetime(2026, 12, 1, 9, 30, tzinfo=dt.UTC))

    assert cell(get_html(scorer_client, stage), "Time") == "Tue 1 Dec 10:30 CET"


def facet_row_renders_every_column(scorer_client, tournament, league, stage):
    home = TeamFactory(league=league, name="Red Giants")
    away = TeamFactory(league=league, name="Blue Sharks")
    field = FieldFactory(tournament=tournament, name="Pitch A")
    start = timezone.make_aware(dt.datetime(2026, 5, 1, 9, 30))
    FieldAvailabilityFactory(
        field=field, date=start.date(), starts_at=dt.time(9, 0), ends_at=dt.time(17, 0)
    )
    match = MatchFactory(
        stage=stage,
        group=1,
        sequence=1,
        code="RR-A",
        home_team=home,
        away_team=away,
        scheduled_start=start,
        field=field,
        duration=dt.timedelta(minutes=25),
    )
    referee = RefereeFactory(
        tournament=tournament, person__first_name="Alice", person__last_name="Smith"
    )
    PersonAvailabilityFactory(
        referee=referee,
        starts_at=timezone.make_aware(dt.datetime(2026, 5, 1, 8, 0)),
        ends_at=timezone.make_aware(dt.datetime(2026, 5, 1, 18, 0)),
    )
    RefereeLeagueEligibilityFactory(referee=referee, league=league)
    MatchRefereeFactory(match=match, referee=referee, role="main")

    html = get_html(scorer_client, stage)
    for column in COLUMNS:
        assert re.search(rf"<th\b[^>]*>\s*{re.escape(column)}\s*</th>", html)
    assert re.findall(r'<td\b[^>]*data-label="([^"]+)"', html) == COLUMNS
    assert cell(html, "Match") == "RR-A"
    assert cell(html, "Teams") == "Red Giants vs Blue Sharks"
    assert cell(html, "Status / result") == "Scheduled —"
    assert "status-scheduled" in html
    # Tournament timezone is Europe/London: 09:30 UTC is 10:30 BST.
    assert cell(html, "Time") == "Fri 1 May 10:30 BST"
    assert cell(html, "Field") == "Pitch A"
    assert cell(html, "Referees") == "AS"
    edit_url = reverse(
        "soccer:match_edit", kwargs={"slug": tournament.slug, "number": match.number}
    )
    assert f'href="{edit_url}"' in html
    assert 'aria-label="Open RR-A: Red Giants vs Blue Sharks"' in html
    assert f'href="{progress_url(stage)}"' in html
    assert "Refresh" in html


def facet_completed_row_shows_score(scorer_client, stage):
    reported(stage, Match.Status.COMPLETED, home_goals=3, away_goals=1, group=1)
    html = get_html(scorer_client, stage)
    assert cell(html, "Status / result") == f"Completed 3{SCORE_SEPARATOR}1"
    assert "status-completed" in html


def facet_unplaced_row_shows_explicit_missing_copy(scorer_client, stage):
    MatchFactory(stage=stage, group=1, scheduled_start=None, field=None)
    html = get_html(scorer_client, stage)
    # D-SCH-1 (#376): a generated match without a time is "Not scheduled", not "Scheduled".
    assert cell(html, "Status / result") == "Not scheduled —"
    assert cell(html, "Time") == "Not scheduled"
    assert cell(html, "Field") == "No field"
    assert cell(html, "Referees") == "No refs"


def facet_finished_match_without_a_time_shows_a_dash_not_not_scheduled(
    scorer_client, stage, status
):
    # "Not scheduled" is only for matches still to be played (#376).
    reported(stage, status, group=1, scheduled_start=None, field=None)
    html = get_html(scorer_client, stage)
    assert cell(html, "Time") == "—"
    assert "Not scheduled" not in html


def facet_schedule_button_is_called_schedule(host_client, stage):
    MatchFactory(stage=stage, group=1, scheduled_start=None, field=None)
    html = get_html(host_client, stage)
    assert ">Schedule</a>" in html
    assert "Adjust schedule" not in html


def facet_not_scheduled_badge_links_to_the_schedule_route(host_client, stage):
    match = MatchFactory(stage=stage, group=1, scheduled_start=None, field=None)
    html = get_html(host_client, stage)
    schedule_url = reverse(
        "soccer:match_schedule",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    time_cell = re.search(r'<td\b[^>]*data-label="Time"[^>]*>([\s\S]*?)</td>', html).group(1)
    link = rf'<a class="progress-missing" href="{re.escape(schedule_url)}"[^>]*>Not scheduled</a>'
    assert re.search(link, time_cell)


def facet_unresolved_teams_show_placeholders(scorer_client, league):
    stage = make_stage(league, STAGE_TYPE_SINGLE_ELIM)
    MatchFactory(
        stage=stage,
        code="SOC#2:F",
        home_team=None,
        away_team=None,
        home_placeholder="Winner of SF1",
        away_placeholder="Winner of SF2",
    )
    html = get_html(scorer_client, stage)
    assert cell(html, "Teams") == "Winner SF1 vs Winner SF2"


class TestNextRoundCta:
    @pytest.fixture
    def swiss_stage(self):
        return make_swiss_stage_with_completed_round_1()[2]

    def _client(self, client, stage, role):
        user = UserFactory()
        stage.league.tournament.memberships.create(user=user, role=role)
        client.force_login(user)
        return client

    def facet_host_sees_cta_when_round_can_be_generated(self, client, swiss_stage):
        response = self._client(client, swiss_stage, "host").get(progress_url(swiss_stage))
        assert response.context["todo_next"].step == "swiss_round"
        league = swiss_stage.league
        confirm_url = reverse(
            "tournament:stage_next_round_confirm",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": swiss_stage.pk},
        )
        assert confirm_url in response.content.decode()
        assert "Generate round 2 of 3" in response.content.decode()

    def facet_a_schedule_viewer_never_sees_cta(self, client, swiss_stage, schedule_viewer_for):
        response = schedule_viewer_for(swiss_stage.league.tournament).get(progress_url(swiss_stage))
        assert not (
            response.context["todo_next"] and response.context["todo_next"].step == "swiss_round"
        )
        assert "Generate round" not in response.content.decode()

    def facet_hidden_when_not_generatable(self, client, league, stage_type, config):
        stage = make_stage(league, stage_type)
        SoccerStageConfigFactory(stage=stage, **config)
        for _ in range(4):
            StageEntryFactory(stage=stage)
        response = self._client(client, stage, "host").get(progress_url(stage))
        assert not (
            response.context["todo_next"] and response.context["todo_next"].step == "swiss_round"
        )
        assert "Generate round" not in response.content.decode()

    @pytest.mark.sweep
    @pytest.mark.django_db
    def test_scenarios(self, request):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request) as get:  # host_sees_cta_when_round_can_be_generated
            self.facet_host_sees_cta_when_round_can_be_generated(
                client=get("client"), swiss_stage=get("swiss_stage")
            )
        with facet(request) as get:  # a_schedule_viewer_never_sees_cta
            self.facet_a_schedule_viewer_never_sees_cta(
                client=get("client"),
                swiss_stage=get("swiss_stage"),
                schedule_viewer_for=get("schedule_viewer_for"),
            )
        for p0 in cases(
            ("stage_type", "config"),
            [
                (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}),
                (STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 4}),
                (STAGE_TYPE_SWISS, {"swiss_rounds": 3}),  # no round 1 yet
            ],
        ):
            with facet(request) as get:  # hidden_when_not_generatable
                self.facet_hidden_when_not_generatable(
                    client=get("client"), league=get("league"), **p0
                )


def stage_action_url(name, stage):
    league = stage.league
    return reverse(
        f"tournament:{name}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


class TestEmptyStageNextSteps:
    def facet_no_teams_points_host_at_entries(self, host_client, stage):
        html = get_html(host_client, stage)
        assert "No teams entered" in html
        assert stage_action_url("entry_list", stage) in html
        assert "matches reported" not in html

    def facet_teams_without_fixtures_points_host_at_generator(self, host_client, stage):
        StageEntryFactory(stage=stage)
        StageEntryFactory(stage=stage)
        StageEntryFactory(stage=stage, status=StageEntry.Status.WITHDRAWN)
        html = get_html(host_client, stage)
        assert "2 teams entered, no fixtures yet" in html
        assert stage_action_url("stage_generate_fixtures_confirm", stage) in html
        assert "matches reported" not in html

    def facet_schedule_viewer_sees_neutral_text_without_links(self, schedule_viewer_for, stage):
        StageEntryFactory(stage=stage)
        html = get_html(schedule_viewer_for(stage.league.tournament), stage)
        assert "No fixtures yet" in html
        assert stage_action_url("entry_list", stage) not in html
        assert stage_action_url("stage_generate_fixtures_confirm", stage) not in html

    def facet_unplaced_fixtures_keep_autoplace_alert(self, host_client, stage):
        MatchFactory(stage=stage, group=1, scheduled_start=None)
        html = get_html(host_client, stage)
        assert "1 match is not yet scheduled" in html
        assert stage_action_url("stage_autoplace_confirm", stage) in html
        assert "0 of 1 matches reported" in html
        assert "No teams entered" not in html

    @pytest.mark.django_db
    def test_scenarios(self, request, stage):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, stage) as get:  # no_teams_points_host_at_entries
            self.facet_no_teams_points_host_at_entries(host_client=get("host_client"), stage=stage)
        with facet(request, stage) as get:  # teams_without_fixtures_points_host_at_generator
            self.facet_teams_without_fixtures_points_host_at_generator(
                host_client=get("host_client"), stage=stage
            )
        with facet(request, stage) as get:  # schedule_viewer_sees_neutral_text_without_links
            self.facet_schedule_viewer_sees_neutral_text_without_links(
                schedule_viewer_for=get("schedule_viewer_for"), stage=stage
            )
        with facet(request, stage) as get:  # unplaced_fixtures_keep_autoplace_alert
            self.facet_unplaced_fixtures_keep_autoplace_alert(
                host_client=get("host_client"), stage=stage
            )


def facet_se_round_label_names_the_page_playoff():
    from soccer.stages.sections import _se_round_label

    assert [_se_round_label(f"L#1:{x}") for x in ("PO", "F", "3RD")] == [
        "Play-off",
        "Final",
        "Third place",
    ]


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios(request, stage):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request, stage) as get:  # stage_under_another_league_404s
        facet_stage_under_another_league_404s(
            scorer_client=get("scorer_client"), tournament=get("tournament"), stage=stage
        )
    with facet(request, stage) as get:  # header_counts_skip_byes_and_treat_cancelled_as_reported
        facet_header_counts_skip_byes_and_treat_cancelled_as_reported(
            scorer_client=get("scorer_client"), stage=stage
        )
    with facet(request, stage) as get:  # header_counts_leave_out_swiss_rounds_planned_ahead
        facet_header_counts_leave_out_swiss_rounds_planned_ahead(
            host_client=get("host_client"), league=get("league")
        )
    with facet(
        request, stage
    ) as get:  # a_round_reported_in_full_is_complete_despite_rounds_planned_ahead
        facet_a_round_reported_in_full_is_complete_despite_rounds_planned_ahead(
            league=get("league")
        )
    with facet(request, stage) as get:  # round_robin_sections_by_group_then_sequence
        facet_round_robin_sections_by_group_then_sequence(
            scorer_client=get("scorer_client"), stage=stage
        )
    with facet(request, stage) as get:  # swiss_sections_by_round
        facet_swiss_sections_by_round(scorer_client=get("scorer_client"), league=get("league"))
    with facet(request, stage) as get:  # swiss_match_without_round_renders_in_fallback_section
        facet_swiss_match_without_round_renders_in_fallback_section(
            scorer_client=get("scorer_client"), stage=stage
        )
    with facet(request, stage) as get:  # single_elim_sections_follow_bracket_order
        facet_single_elim_sections_follow_bracket_order(
            scorer_client=get("scorer_client"), league=get("league")
        )
    for p0 in cases(
        ("code", "label"),
        [
            ("SOC#2:F", "Final"),
            ("SOC#2:SF2", "Semi-finals"),
            ("SOC#2:QF4", "Quarter-finals"),
            ("SOC#2:X", "X"),
            ("NOCOLON", "NOCOLON"),
        ],
    ):
        with facet(request, stage) as get:  # se_round_label
            facet_se_round_label(**p0)
    with facet(request, stage) as get:  # time_cell_names_the_tournament_zone
        facet_time_cell_names_the_tournament_zone(
            scorer_client=get("scorer_client"), tournament=get("tournament"), stage=stage
        )
    with facet(request, stage) as get:  # row_renders_every_column
        facet_row_renders_every_column(
            scorer_client=get("scorer_client"),
            tournament=get("tournament"),
            league=get("league"),
            stage=stage,
        )
    with facet(request, stage) as get:  # completed_row_shows_score
        facet_completed_row_shows_score(scorer_client=get("scorer_client"), stage=stage)
    with facet(request, stage) as get:  # unplaced_row_shows_explicit_missing_copy
        facet_unplaced_row_shows_explicit_missing_copy(
            scorer_client=get("scorer_client"), stage=stage
        )
    for p0 in cases("status", [Match.Status.CANCELLED, Match.Status.COMPLETED]):
        with facet(
            request, stage
        ) as get:  # finished_match_without_a_time_shows_a_dash_not_not_scheduled
            facet_finished_match_without_a_time_shows_a_dash_not_not_scheduled(
                scorer_client=get("scorer_client"), stage=stage, **p0
            )
    with facet(request, stage) as get:  # schedule_button_is_called_schedule
        facet_schedule_button_is_called_schedule(host_client=get("host_client"), stage=stage)
    with facet(request, stage) as get:  # not_scheduled_badge_links_to_the_schedule_route
        facet_not_scheduled_badge_links_to_the_schedule_route(
            host_client=get("host_client"), stage=stage
        )
    with facet(request, stage) as get:  # unresolved_teams_show_placeholders
        facet_unresolved_teams_show_placeholders(
            scorer_client=get("scorer_client"), league=get("league")
        )
    with facet(request, stage) as get:  # se_round_label_names_the_page_playoff
        facet_se_round_label_names_the_page_playoff()
