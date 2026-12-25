"""Host-only activity log: scoping, access, filters, labels and CSV."""

import csv
import datetime
import io
import re
from zoneinfo import ZoneInfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from core.activity.audit import log_change, log_created
from core.activity.page import change_rows, snapshot_rows
from core.models import Field, League, Team
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.tests.factories import MatchFactory
from tests.facets import scenario
from tests.helpers import change, url

pytestmark = pytest.mark.django_db

UPDATE = LogEntry.Action.UPDATE


def team_in(tournament, name="Robo Raptors"):
    league = League.objects.filter(tournament=tournament, abbrev="IR").first()
    league = league or LeagueFactory(tournament=tournament, abbrev="IR")
    return TeamFactory(league=league, name=name)


def log_team(team, *, actor=None, at=None, changes=None, extra=None):
    entry = log_change(
        team,
        action=UPDATE,
        actor=actor,
        changes=changes or {"name": ["Old", "New"]},
        extra=extra,
    )
    if at is not None:
        LogEntry.objects.filter(pk=entry.pk).update(timestamp=at)
    return entry


def reprs(response):
    return [e.object_repr for e in response.context["page_obj"]]


@pytest.fixture
def team(tournament):
    return team_in(tournament)


@pytest.fixture
def empty_log(host, stage, team):
    """Nothing is logged yet; the tournament, its host, a stage and a team are there."""
    LogEntry.objects.all().delete()


def facet_filters_by_actor_kind_and_dates(host_client, tournament, team, host):
    tz = ZoneInfo(tournament.timezone)
    anna = UserFactory(email="anna@example.test")
    match = MatchFactory(stage__league=team.league)
    LogEntry.objects.all().delete()
    log_team(team, actor=host, at=datetime.datetime(2027, 3, 20, 10, 0, tzinfo=tz))
    log_team(team, actor=anna, at=datetime.datetime(2027, 3, 21, 23, 30, tzinfo=tz))
    log_change(
        match,
        action=UPDATE,
        actor=anna,
        changes={"home_goals": ["1", "2"]},
    )
    LogEntry.objects.filter(content_type__model="match").update(
        timestamp=datetime.datetime(2027, 3, 22, 9, 0, tzinfo=tz)
    )
    team_ct = ContentType.objects.get_for_model(Team).pk

    def count(**query):
        return (
            host_client.get(url("activity", tournament), query).context["page_obj"].paginator.count
        )

    assert count() == 3
    assert count(who=anna.pk) == 2
    assert count(what=team_ct) == 2
    assert count(who=anna.pk, what=team_ct) == 1
    # Whole days in the tournament time zone, both ends inclusive.
    assert count(**{"from": "2027-03-21", "to": "2027-03-21"}) == 1
    assert count(**{"from": "2027-03-21"}) == 2
    assert count(to="2027-03-20") == 1
    assert count(**{"from": "not-a-date", "to": "2027-13-45"}) == 3


def facet_foreign_ids_in_filter_ignored(host_client, tournament, team):
    other = TournamentFactory()
    foreign_team = team_in(other, "Foreign Fox")
    foreign_user = UserFactory()
    LogEntry.objects.all().delete()
    log_team(foreign_team, actor=foreign_user)
    log_team(team)

    response = host_client.get(
        url("activity", tournament), {"who": foreign_user.pk, "what": "9999"}
    )

    assert response.status_code == 200
    assert "Foreign Fox" not in response.content.decode()
    assert reprs(response) == [str(team)]


def facet_update_shows_old_and_new_values_and_a_system_entry_says_so(host_client, tournament, team):
    log_team(team, changes={"name": ["Old Name", "New Name"]})

    html = host_client.get(url("activity", tournament)).content.decode()

    assert "System" in html  # no actor

    assert '<span class="diff-old">Old Name</span>' in html
    assert '<span class="diff-new">New Name</span>' in html


def facet_csv_matches_filtered_rows_and_neutralises_spreadsheet_formulas(
    host_client, tournament, team, host
):
    anna = UserFactory(email="anna@example.test")
    LogEntry.objects.all().delete()
    log_team(team, actor=host, changes={"name": ["Old", "New"], "city": ["A", "B"]})
    log_team(team, actor=anna)
    formula = team_in(tournament, "=HYPERLINK(1)")
    log_team(formula, actor=anna)

    unfiltered = host_client.get(url("activity_csv", tournament))
    assert any(row[4] == "'" + str(formula) for row in _csv_rows(unfiltered)), "formula neutralised"
    page = host_client.get(url("activity", tournament), {"who": host.pk})
    response = host_client.get(url("activity_csv", tournament), {"who": host.pk})

    assert response["Content-Type"].startswith("text/csv")
    assert "attachment" in response["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    assert rows[0] == [
        "when",
        "who",
        "action",
        "kind",
        "object",
        "changes",
        "before",
        "after",
        "league",
        "teams",
        "source",
        "event",
    ]
    assert len(rows) - 1 == page.context["page_obj"].paginator.count == 1
    when, who, action, kind, obj, changes, _before, _after, *_tags = rows[1]
    assert who == host.email
    assert action == "updated"
    assert kind == "team"
    assert obj == str(team)
    assert changes == "name: Old → New; city: A → B"
    assert datetime.datetime.fromisoformat(when).utcoffset() is not None


def facet_pre_launch_entries_hidden(host_client, tournament, team):
    LogEntry.objects.bulk_create(
        [
            LogEntry(
                content_type=ContentType.objects.get_for_model(Team),
                object_pk=str(team.pk),
                object_repr="Legacy Team",
                action=UPDATE,
                changes={},
            )
        ]
    )

    response = host_client.get(url("activity", tournament))

    assert reprs(response) == []
    assert "Legacy Team" not in response.content.decode()


def facet_sidebar_link_only_for_hosts(client_for, tournament):
    page_url = url("dashboard", tournament)
    assert url("activity", tournament) in client_for("host").get(page_url).content.decode()
    # Committees hold mail.send, so the link must not share the Mail item's check.
    committee = client_for("soccer.committee").get(page_url).content.decode()
    assert url("mail_outgoing", tournament) in committee
    assert url("activity", tournament) not in committee


def _created_match_entries(team, count):
    """``count`` created-Match entries that all point at the same stage and teams."""
    away = TeamFactory(league=team.league)
    stage = StageFactory(league=team.league)
    matches = [MatchFactory(stage=stage, home_team=team, away_team=away) for _ in range(count)]
    LogEntry.objects.all().delete()
    log_created(matches)


def facet_list_and_csv_query_counts_are_bounded(
    host_client, tournament, team, django_assert_max_num_queries
):
    _created_match_entries(team, 12)
    host_client.get(url("activity", tournament))  # warm the caches

    # The page's fixed chrome (session, sidebar, ...) is ~21 queries, the filter choices
    # (leagues, teams, referees, fields, events, not-yet-indexed) 6 more, plus one per
    # distinct FK value in the created rows' summaries; 12 unmemoised FK lookups per column
    # would add 24+. The shell also counts the Drafts (P-N12b) and the events waiting to be
    # published (publish bar, P-C19); PostgreSQL counts the session save's savepoint pair too.
    with django_assert_max_num_queries(
        40
    ):  # + the running-tournaments banner, the sidebar's application link and the open-enquiry count
        page = host_client.get(url("activity", tournament))
    with django_assert_max_num_queries(17):  # + league and team names, once per chunk
        response = host_client.get(url("activity_csv", tournament))
        body = b"".join(response.streaming_content).decode()

    assert len(page.context["page_obj"]) == 12
    assert len(body.splitlines()) == 13
    assert "home team: Robo Raptors" in body  # FK values resolved (once, memoised)


def _csv_rows(response):
    return list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))


def facet_a_run_of_daily_digest_entries_folds_into_one_closed_row(host_client, tournament, team):
    def digest_queued(day):  # what generate_regular_notifications saves
        tournament.pending_digest_sent_on = datetime.date(2026, 7, day)
        tournament.save(update_fields=["pending_digest_sent_on"])

    digest_queued(1)
    log_team(team)
    digest_queued(2)
    digest_queued(3)
    page = host_client.get(url("activity", tournament))
    html = page.content.decode()

    # Newest first: the run of two, the team's change, the lone older digest.
    assert [len(row["digests"]) for row in page.context["rows"]] == [2, 0, 1]
    [run] = re.findall(r"<details[^>]*data-digest-run[^>]*>.*?</summary>", html, re.S)
    assert run.endswith("<summary>Daily approval digest queued, 2 times</summary>")
    assert " open" not in run
    assert html.count("Daily approval digest queued") == 2
    rows = _csv_rows(host_client.get(url("activity_csv", tournament)))
    assert [row[5] for row in rows[1:]] == [
        "Daily approval digest queued",
        "Daily approval digest queued",
        "name: Old → New",
        "Daily approval digest queued",
    ]


def facet_datetime_diffs_render_in_tournament_time_zone(host_client, tournament, team):
    change(tournament, timezone="America/New_York")
    match = MatchFactory(
        stage__league=team.league,
        scheduled_start=datetime.datetime(2027, 3, 20, 15, 0, tzinfo=datetime.UTC),
    )
    LogEntry.objects.all().delete()
    change(
        match, scheduled_start=datetime.datetime(2027, 3, 20, 16, 0, tzinfo=datetime.UTC)
    )  # EDT is UTC-4
    log_team(team, at=datetime.datetime(2027, 3, 20, 15, 30, tzinfo=datetime.UTC))
    log_change(team.league, action=UPDATE, changes={"day_starts_at": ["09:00:00", "10:00:00"]})

    html = host_client.get(url("activity", tournament)).content.decode()
    assert "Sat 20 Mar 11:30" in html and "Sat 20 Mar 15:30" not in html, "the when column"
    assert '<span class="diff-old">Sat 20 Mar 11:00 EDT</span>' in html
    assert '<span class="diff-new">Sat 20 Mar 12:00 EDT</span>' in html

    rows = _csv_rows(host_client.get(url("activity_csv", tournament)))
    assert any("Sat 20 Mar 11:00 EDT → Sat 20 Mar 12:00 EDT" in row[5] for row in rows[1:])
    assert any(row[5].endswith("09:00 → 10:00") for row in rows[1:]), "a daily hour has no zone"


def facet_blank_values_show_as_dashes(host_client, tournament, team):
    match = MatchFactory(stage__league=team.league)
    LogEntry.objects.all().delete()
    log_change(match, action=UPDATE, changes={"home_goals": ["None", "3"], "notes": ["", "x"]})

    html = host_client.get(url("activity", tournament)).content.decode()
    assert '<span class="diff-old">—</span> → <span class="diff-new">3</span>' in html
    assert "None" not in html.split("<tbody>")[1]

    (_, row) = _csv_rows(host_client.get(url("activity_csv", tournament)))
    assert ": — → 3" in row[5]
    assert "None" not in row[5]


def facet_extreme_dates_are_no_bound(host_client, tournament, team):
    change(tournament, timezone="Asia/Tokyo")
    LogEntry.objects.all().delete()
    log_team(team)
    for query in ({"to": "9999-12-31"}, {"from": "0001-01-01"}, {"from": "9999-12-31"}):
        response = host_client.get(url("activity_csv", tournament), query)
        assert response.status_code == 200
        page = host_client.get(url("activity", tournament), query)
        expected = 0 if query == {"from": "9999-12-31"} else 1
        assert page.context["page_obj"].paginator.count == expected, query


def facet_csv_safe_guards_formula_prefixes():
    from core.csv_safe import csv_safe

    for prefix in ("=", "+", "-", "@", "\t", "\r"):
        assert csv_safe(f"{prefix}cmd") == f"'{prefix}cmd"
    assert csv_safe("plain") == "plain"
    assert csv_safe(None) == ""


def facet_deleted_actor_falls_back_to_stored_email(host_client, tournament, team):
    gone = UserFactory(email="gone@example.test")
    match = MatchFactory(stage__league=team.league)
    LogEntry.objects.all().delete()
    log_team(team, actor=gone)
    log_change(
        match,
        action=UPDATE,
        actor=gone,
        changes={"home_goals": ["1", "2"]},
        extra={"via_token": {"id": 7, "match": "IR#1:3"}},
    )
    LogEntry.objects.update(actor_email=gone.email)
    gone.delete()
    assert not LogEntry.objects.filter(actor__isnull=False).exists()

    html = host_client.get(url("activity", tournament)).content.decode()
    assert "Referee app link for IR#1:3 (issued by gone@example.test)" in html
    assert '<td data-label="Who">gone@example.test</td>' in html
    assert "System" not in html.split("<tbody>")[1]


def facet_garbage_and_oversized_filter_values_are_ignored(host_client, tournament, team):
    log_team(team)
    huge = str(2**63)
    for query in ({"who": "abc", "what": "", "from": "x"}, {"who": huge, "what": huge}):
        assert host_client.get(url("activity", tournament), query).status_code == 200, query
    html = host_client.get(
        url("activity", tournament), {"who": "", "what": "", "from": "2027-01-01"}
    )
    assert "activity.csv?from=2027-01-01" in html.content.decode(), "the download keeps filters"


def _created_and_deleted_team(tournament):
    """A team created then deleted through the ORM, so auditlog records both full rows."""
    league = League.objects.filter(tournament=tournament, abbrev="VIS").first()
    league = league or LeagueFactory(tournament=tournament, abbrev="VIS")
    LogEntry.objects.all().delete()
    doomed = Team.objects.create(league=league, name="Doomed Team", mentor_name="Ann")
    doomed.delete()


def facet_created_and_deleted_rows_list_readable_values_on_the_page_and_in_the_csv(
    host_client, tournament
):
    _created_and_deleted_team(tournament)

    response = host_client.get(url("activity", tournament))
    page_rows = {row["action"][0]: row for row in response.context["rows"]}
    created = page_rows["created"]
    assert [label for label, _ in created["summary"]] == ["league", "name", "mentor name"]
    assert created["more"] == 0
    assert page_rows["deleted"]["summary"] == []
    assert 'name <span class="diff-new">Doomed Team</span>' in response.content.decode()
    rows = _csv_rows(host_client.get(url("activity_csv", tournament)))[1:]
    changes = {row[2]: row[5] for row in rows}
    for action in ("created", "deleted"):
        text = changes[action]
        assert "name: Doomed Team" in text
        assert "mentor name: Ann" in text
        assert "league: " in text
        assert ".None" not in text
        assert "ID" not in text.split(": ")[0::2]
        assert "created at" not in text
        assert "—" not in text
        assert "{}" not in text
    # A deleted team is named without the entry of its creation, too.
    LogEntry.objects.filter(action=LogEntry.Action.CREATE).delete()
    assert "Doomed Team" in host_client.get(url("activity", tournament)).content.decode()


def facet_created_referee_summary_skips_tournament(host_client, tournament):
    from core.tests.factories import PersonFactory
    from soccer.models import Referee

    person = PersonFactory(tournament=tournament, first_name="Mia", last_name="Schulz")
    LogEntry.objects.all().delete()
    Referee.objects.create(tournament=tournament, person=person)

    (row,) = host_client.get(url("activity", tournament)).context["rows"]
    assert row["summary"] == [("person", "Schulz, Mia"), ("active", "True")]


def facet_update_rows_leave_out_auto_timestamps_and_follow_model_field_order(
    host_client, tournament, league, stage
):
    # jsonb on PostgreSQL reorders keys; rows must not depend on the stored order.
    match = MatchFactory(stage=stage)
    log_change(
        match,
        action=LogEntry.Action.UPDATE,
        changes={
            "away_goals": ["1", "2"],
            "home_goals": ["0", "3"],
            "updated_at": ["2026-06-27 18:49:00+00:00", "2026-10-21 00:17:00+00:00"],
        },
    )
    html = host_client.get(url("activity", tournament)).content
    assert b"home goals" in html
    assert b"updated at" not in html
    assert html.index(b"home goals") < html.index(b"away goals")


def facet_field_league_link_changes_render_on_page_and_csv(host_client, tournament, league):
    from core.tests.factories import FieldFactory

    field = FieldFactory(tournament=tournament)
    field.leagues.set([league])
    field.leagues.remove(league)
    reverse_side = FieldFactory(tournament=tournament, name="Field 7")
    league.fields.add(reverse_side)  # logged on the League under the Field's ``leagues`` name
    html = host_client.get(url("activity", tournament)).content.decode()
    assert f"added {league}" in html
    assert f"removed {league}" in html
    assert "added Field 7" in html
    body = b"".join(host_client.get(url("activity_csv", tournament)).streaming_content)
    assert f"added {league}".encode() in body


def _schedule_entry(stage, tournament):
    # Hand-written by an older schedule editor: raw ints and dicts instead of auditlog's text.
    from core.tests.factories import FieldFactory

    field = Field.objects.filter(tournament=tournament, name="Field 3").first()
    field = field or FieldFactory(tournament=tournament, name="Field 3")
    match = MatchFactory(stage=stage)
    LogEntry.objects.all().delete()
    return log_change(
        match,
        action=UPDATE,
        changes={
            "scheduled_start": ["None", "2027-03-03 14:00:00+01:00"],
            "field": ["None", str(field.pk)],
            "version": [2, 3],
            "referees": [{}, {"1": "main", "2": "assistant"}],
        },
    )


def facet_change_rows_read_non_text_values(tournament, stage):
    entry = _schedule_entry(stage, tournament)

    rows = change_rows(entry, {}, tz=datetime.UTC)

    assert ("field", "—", "Field 3") in rows
    assert ("scheduled start", "—", "Wed 3 Mar 13:00 UTC") in rows
    assert ("version", "2", "3") in rows
    assert ("referees", "—", "1: main, 2: assistant") in rows
    assert entry.changes["version"] == [2, 3]  # the stored entry is left as it is


def facet_created_entry_with_non_text_values_summarises(tournament, stage):
    match = MatchFactory(stage=stage)
    entry = log_change(
        match,
        action=LogEntry.Action.CREATE,
        changes={"version": ["None", 0], "referees": ["None", {"4": "main"}]},
    )

    # The dict used to fail the empty-value check; links are left out of summaries anyway.
    assert snapshot_rows(entry, {}, tz=datetime.UTC) == [("version", "0")]


def facet_entry_with_non_text_values_renders_on_page_and_csv(host_client, tournament, stage):
    change(tournament, timezone="UTC")
    _schedule_entry(stage, tournament)

    response = host_client.get(url("activity", tournament))

    assert response.status_code == 200
    html = response.content.decode()
    assert '<span class="diff-old">2</span> → <span class="diff-new">3</span>' in html
    assert '<span class="diff-new">1: main, 2: assistant</span>' in html
    (_, row) = _csv_rows(host_client.get(url("activity_csv", tournament)))
    assert "version: 2 → 3" in row[5]


def facet_entry_auditlog_cannot_display_falls_back_to_raw_values(host_client, tournament, team):
    entry = log_team(team, changes={"name": ["Old", "New"]})
    # Not an old/new pair, and on a model that no longer exists.
    gone = ContentType.objects.create(app_label="core", model="retiredthing")
    LogEntry.objects.filter(pk=entry.pk).update(content_type=gone, changes={"name": 7})

    response = host_client.get(url("activity", tournament))

    assert response.status_code == 200
    assert '<span class="diff-new">7</span>' in response.content.decode()


test_changes_render_as_text_on_the_page_and_in_the_csv = scenario("empty_log", "host_client")
test_the_list_scopes_filters_and_labels_the_entries = pytest.mark.sweep(
    scenario(
        "empty_log",
        "host_client",
        facets=[
            facet_filters_by_actor_kind_and_dates,
            facet_foreign_ids_in_filter_ignored,
            facet_garbage_and_oversized_filter_values_are_ignored,
            facet_update_shows_old_and_new_values_and_a_system_entry_says_so,
            facet_pre_launch_entries_hidden,
            facet_deleted_actor_falls_back_to_stored_email,
            facet_sidebar_link_only_for_hosts,
        ],
    )
)
test_the_csv_matches_the_page_and_stays_bounded = pytest.mark.sweep(
    scenario(
        "empty_log",
        "host_client",
        facets=[
            facet_csv_matches_filtered_rows_and_neutralises_spreadsheet_formulas,
            facet_list_and_csv_query_counts_are_bounded,
            facet_created_and_deleted_rows_list_readable_values_on_the_page_and_in_the_csv,
            facet_created_referee_summary_skips_tournament,
        ],
    )
)
