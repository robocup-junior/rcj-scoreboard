"""Host-only activity log: scoping, access, filters, labels and CSV."""

import csv
import datetime
import inspect
import io
import re
from zoneinfo import ZoneInfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.activity.audit import created_changes, log_change
from core.activity.page import change_rows, snapshot_rows
from core.models import Field, League, Team, UserPreference
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

UPDATE = LogEntry.Action.UPDATE


def activity_url(tournament, name="activity"):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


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


def _host_sees_only_own_tournament(host_client, tournament, team):
    other = TournamentFactory()
    foreign = team_in(other, "Foreign Fox")
    LogEntry.objects.all().delete()
    log_team(team)
    log_team(foreign)

    response = host_client.get(activity_url(tournament))

    assert response.status_code == 200
    assert reprs(response) == [str(team)]
    assert "Foreign Fox" not in response.content.decode()


def _filters_by_actor_kind_and_dates(host_client, tournament, team, host):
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
        return host_client.get(activity_url(tournament), query).context["page_obj"].paginator.count

    assert count() == 3
    assert count(who=anna.pk) == 2
    assert count(what=team_ct) == 2
    assert count(who=anna.pk, what=team_ct) == 1
    # Whole days in the tournament time zone, both ends inclusive.
    assert count(**{"from": "2027-03-21", "to": "2027-03-21"}) == 1
    assert count(**{"from": "2027-03-21"}) == 2
    assert count(to="2027-03-20") == 1
    assert count(**{"from": "not-a-date", "to": "2027-13-45"}) == 3


def _foreign_ids_in_filter_ignored(host_client, tournament, team):
    other = TournamentFactory()
    foreign_team = team_in(other, "Foreign Fox")
    foreign_user = UserFactory()
    LogEntry.objects.all().delete()
    log_team(foreign_team, actor=foreign_user)
    log_team(team)

    response = host_client.get(activity_url(tournament), {"who": foreign_user.pk, "what": "9999"})

    assert response.status_code == 200
    assert "Foreign Fox" not in response.content.decode()
    assert reprs(response) == [str(team)]


def _garbage_filter_values_are_ignored(host_client, tournament, team):
    log_team(team)
    response = host_client.get(activity_url(tournament), {"who": "abc", "what": "", "from": "x"})
    assert response.status_code == 200


def _deleted_team_still_listed(host_client, tournament, team):
    LogEntry.objects.all().delete()
    team.delete()

    response = host_client.get(activity_url(tournament))

    assert "Robo Raptors" in response.content.decode()
    assert "deleted" in response.content.decode()


def _referee_app_label(host_client, tournament, team, host):
    match = MatchFactory(stage__league=team.league)
    LogEntry.objects.all().delete()
    log_change(
        match,
        action=UPDATE,
        actor=host,
        changes={"home_goals": ["1", "2"]},
        extra={"via_token": {"id": 7, "match": "IR#1:3"}},
    )

    html = host_client.get(activity_url(tournament)).content.decode()

    assert f"Referee app link for IR#1:3 (issued by {host.email})" in html


def _system_label_without_actor(host_client, tournament, team):
    LogEntry.objects.all().delete()
    log_team(team)
    assert "System" in host_client.get(activity_url(tournament)).content.decode()


def _update_shows_old_and_new_values(host_client, tournament, team):
    LogEntry.objects.all().delete()
    log_team(team, changes={"name": ["Old Name", "New Name"]})

    html = host_client.get(activity_url(tournament)).content.decode()

    assert '<span class="diff-old">Old Name</span>' in html
    assert '<span class="diff-new">New Name</span>' in html


def _csv_matches_filtered_rows(host_client, tournament, team, host):
    anna = UserFactory(email="anna@example.test")
    LogEntry.objects.all().delete()
    log_team(team, actor=host, changes={"name": ["Old", "New"], "city": ["A", "B"]})
    log_team(team, actor=anna)

    page = host_client.get(activity_url(tournament), {"who": host.pk})
    response = host_client.get(activity_url(tournament, "activity_csv"), {"who": host.pk})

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


def _csv_neutralises_spreadsheet_formulas(host_client, tournament):
    team = team_in(tournament, "=HYPERLINK(1)")
    LogEntry.objects.all().delete()
    log_team(team)

    response = host_client.get(activity_url(tournament, "activity_csv"))

    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    assert rows[1][4] == "'" + str(team)


def _csv_is_not_paged(host_client, tournament, team):
    LogEntry.objects.all().delete()
    for _ in range(55):
        log_team(team)

    page = host_client.get(activity_url(tournament))
    response = host_client.get(activity_url(tournament, "activity_csv"))

    assert len(page.context["page_obj"]) == 50
    assert len(b"".join(response.streaming_content).decode().splitlines()) == 56


def _pre_launch_entries_hidden(host_client, tournament, team):
    LogEntry.objects.all().delete()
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

    response = host_client.get(activity_url(tournament))

    assert reprs(response) == []
    assert "Legacy Team" not in response.content.decode()


def _sidebar_link_only_for_hosts(client_for, tournament):
    url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert activity_url(tournament) in client_for("host").get(url).content.decode()
    assert activity_url(tournament) not in client_for("scorer").get(url).content.decode()
    # Committees hold mail.send, so the link must not share the Mail item's check.
    committee = client_for("soccer.committee").get(url).content.decode()
    assert reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug}) in committee
    assert activity_url(tournament) not in committee


def _download_link_keeps_the_filters(host_client, tournament, team):
    log_team(team)
    html = host_client.get(activity_url(tournament), {"who": "", "what": "", "from": "2027-01-01"})
    assert "activity.csv?from=2027-01-01" in html.content.decode()


def _when_renders_in_tournament_time_zone(host_client, tournament, team):
    tournament.timezone = "America/New_York"
    tournament.save(update_fields=["timezone"])
    LogEntry.objects.all().delete()
    at = datetime.datetime(2027, 3, 20, 15, 0, tzinfo=datetime.UTC)  # EDT is UTC-4
    log_team(team, at=at)

    html = host_client.get(activity_url(tournament)).content.decode()

    assert "Sat 20 Mar 11:00" in html
    assert "Sat 20 Mar 15:00" not in html


def _created_match_entries(team, count):
    """``count`` created-Match entries that all point at the same stage and teams."""
    away = TeamFactory(league=team.league)
    stage = StageFactory(league=team.league)
    matches = [MatchFactory(stage=stage, home_team=team, away_team=away) for _ in range(count)]
    LogEntry.objects.all().delete()
    for match in matches:
        log_change(match, action=LogEntry.Action.CREATE, changes=created_changes(match))


def _list_and_csv_query_counts_are_bounded(
    host_client, tournament, team, django_assert_max_num_queries
):
    _created_match_entries(team, 30)

    # The page's fixed chrome (session, sidebar, ...) is ~21 queries, the filter choices
    # (leagues, teams, referees, fields, events, not-yet-indexed) 6 more, plus one per
    # distinct FK value in the created rows' summaries; 30 unmemoised FK lookups per column
    # would add 60+. The shell also counts the Drafts (P-N12b) and the events waiting to be
    # published (publish bar, P-C19); PostgreSQL counts the session save's savepoint pair too.
    with django_assert_max_num_queries(
        40
    ):  # + the running-tournaments banner, the sidebar's application link and the open-enquiry count
        page = host_client.get(activity_url(tournament))
    with django_assert_max_num_queries(17):  # + league and team names, once per chunk
        response = host_client.get(activity_url(tournament, "activity_csv"))
        body = b"".join(response.streaming_content).decode()

    assert len(page.context["page_obj"]) == 30
    assert len(body.splitlines()) == 31
    assert "home team: Robo Raptors" in body  # FK values resolved (once, memoised)


def _csv_rows(response):
    return list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))


def _a_run_of_daily_digest_entries_folds_into_one_closed_row(host_client, tournament, team):
    LogEntry.objects.all().delete()

    def digest_queued(day):  # what generate_regular_notifications saves
        tournament.pending_digest_sent_on = datetime.date(2026, 7, day)
        tournament.save(update_fields=["pending_digest_sent_on"])

    digest_queued(1)
    log_team(team)
    digest_queued(2)
    digest_queued(3)
    page = host_client.get(activity_url(tournament))
    html = page.content.decode()

    # Newest first: the run of two, the team's change, the lone older digest.
    assert [len(row["digests"]) for row in page.context["rows"]] == [2, 0, 1]
    [run] = re.findall(r"<details[^>]*data-digest-run[^>]*>.*?</summary>", html, re.S)
    assert run.endswith("<summary>Daily approval digest queued, 2 times</summary>")
    assert " open" not in run
    assert html.count("Daily approval digest queued") == 2
    rows = _csv_rows(host_client.get(activity_url(tournament, "activity_csv")))
    assert [row[5] for row in rows[1:]] == [
        "Daily approval digest queued",
        "Daily approval digest queued",
        "name: Old → New",
        "Daily approval digest queued",
    ]


def _datetime_diffs_render_in_tournament_time_zone(host_client, tournament, team):
    tournament.timezone = "America/New_York"
    tournament.save(update_fields=["timezone"])
    match = MatchFactory(
        stage__league=team.league,
        scheduled_start=datetime.datetime(2027, 3, 20, 15, 0, tzinfo=datetime.UTC),
    )
    LogEntry.objects.all().delete()
    match.scheduled_start = datetime.datetime(2027, 3, 20, 16, 0, tzinfo=datetime.UTC)
    match.save()  # EDT is UTC-4

    html = host_client.get(activity_url(tournament)).content.decode()
    assert '<span class="diff-old">Sat 20 Mar 11:00 EDT</span>' in html
    assert '<span class="diff-new">Sat 20 Mar 12:00 EDT</span>' in html

    (_, row) = _csv_rows(host_client.get(activity_url(tournament, "activity_csv")))
    assert "Sat 20 Mar 11:00 EDT → Sat 20 Mar 12:00 EDT" in row[5]


def _blank_values_show_as_dashes(host_client, tournament, team):
    match = MatchFactory(stage__league=team.league)
    LogEntry.objects.all().delete()
    log_change(match, action=UPDATE, changes={"home_goals": ["None", "3"], "notes": ["", "x"]})

    html = host_client.get(activity_url(tournament)).content.decode()
    assert '<span class="diff-old">—</span> → <span class="diff-new">3</span>' in html
    assert "None" not in html.split("<tbody>")[1]

    (_, row) = _csv_rows(host_client.get(activity_url(tournament, "activity_csv")))
    assert ": — → 3" in row[5]
    assert "None" not in row[5]


def _extreme_dates_are_no_bound(host_client, tournament, team):
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])
    LogEntry.objects.all().delete()
    log_team(team)
    for query in ({"to": "9999-12-31"}, {"from": "0001-01-01"}, {"from": "9999-12-31"}):
        for name in ("activity", "activity_csv"):
            response = host_client.get(activity_url(tournament, name), query)
            assert response.status_code == 200
        page = host_client.get(activity_url(tournament), query)
        expected = 0 if query == {"from": "9999-12-31"} else 1
        assert page.context["page_obj"].paginator.count == expected, query


def _csv_safe_guards_formula_prefixes():
    from core.csv_safe import csv_safe

    for prefix in ("=", "+", "-", "@", "\t", "\r"):
        assert csv_safe(f"{prefix}cmd") == f"'{prefix}cmd"
    assert csv_safe("plain") == "plain"
    assert csv_safe(None) == ""


def _deleted_actor_falls_back_to_stored_email(host_client, tournament, team):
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

    html = host_client.get(activity_url(tournament)).content.decode()
    assert "Referee app link for IR#1:3 (issued by gone@example.test)" in html
    assert '<td data-label="Who">gone@example.test</td>' in html
    assert "System" not in html.split("<tbody>")[1]


def _oversized_ids_in_filter_are_ignored(host_client, tournament):
    huge = str(2**63)
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    assert host_client.get(url, {"who": huge, "what": huge}).status_code == 200


def _created_and_deleted_team(tournament):
    """A team created then deleted through the ORM, so auditlog records both full rows."""
    league = League.objects.filter(tournament=tournament, abbrev="VIS").first()
    league = league or LeagueFactory(tournament=tournament, abbrev="VIS")
    LogEntry.objects.all().delete()
    doomed = Team.objects.create(league=league, name="Doomed Team", mentor_name="Ann")
    doomed.delete()


def _csv_lists_readable_values_for_created_and_deleted_rows(host_client, tournament):
    _created_and_deleted_team(tournament)

    rows = _csv_rows(host_client.get(activity_url(tournament, "activity_csv")))[1:]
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


def _created_row_summarises_values_and_deleted_row_shows_dash(host_client, tournament):
    _created_and_deleted_team(tournament)

    response = host_client.get(activity_url(tournament))
    rows = {row["action"][0]: row for row in response.context["rows"]}
    created = rows["created"]
    assert [label for label, _ in created["summary"]] == ["league", "name", "mentor name"]
    assert created["more"] == 0
    assert rows["deleted"]["summary"] == []
    html = response.content.decode()
    assert 'name <span class="diff-new">Doomed Team</span>' in html


def _created_referee_summary_skips_tournament(host_client, tournament):
    from core.tests.factories import PersonFactory
    from soccer.models import Referee

    person = PersonFactory(tournament=tournament, first_name="Mia", last_name="Schulz")
    LogEntry.objects.all().delete()
    Referee.objects.create(tournament=tournament, person=person)

    (row,) = host_client.get(activity_url(tournament)).context["rows"]
    assert row["summary"] == [("person", "Schulz, Mia"), ("active", "True")]


def _update_rows_leave_out_auto_timestamps(host_client, tournament, league, stage):
    match = MatchFactory(stage=stage)
    log_change(
        match,
        action=LogEntry.Action.UPDATE,
        changes={
            "home_goals": ["1", "2"],
            "updated_at": ["2026-06-27 18:49:00+00:00", "2026-10-21 00:17:00+00:00"],
        },
    )
    html = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug})).content
    assert b"home goals" in html
    assert b"updated at" not in html


def _field_league_link_changes_render_on_page_and_csv(host_client, tournament, league):
    from core.tests.factories import FieldFactory

    field = FieldFactory(tournament=tournament)
    field.leagues.set([league])
    field.leagues.remove(league)
    kwargs = {"slug": tournament.slug}
    html = host_client.get(reverse("tournament:activity", kwargs=kwargs)).content.decode()
    assert f"added {league}" in html
    assert f"removed {league}" in html
    body = b"".join(
        host_client.get(reverse("tournament:activity_csv", kwargs=kwargs)).streaming_content
    )
    assert f"added {league}".encode() in body


def _reverse_side_link_changes_render(host_client, tournament, league):
    from core.tests.factories import FieldFactory

    field = FieldFactory(tournament=tournament, name="Field 7")
    league.fields.add(field)  # logged on the League under the Field's ``leagues`` name
    response = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    assert "added Field 7" in response.content.decode()


def _change_rows_follow_model_field_order_not_storage_order(host_client, tournament, stage):
    # jsonb on PostgreSQL reorders keys; rows must not depend on the stored order.
    match = MatchFactory(stage=stage)
    log_change(
        match,
        action=LogEntry.Action.UPDATE,
        changes={"away_goals": ["1", "2"], "home_goals": ["0", "3"]},
    )
    html = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug})).content
    assert html.index(b"home goals") < html.index(b"away goals")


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


def _change_rows_read_non_text_values(tournament, stage):
    entry = _schedule_entry(stage, tournament)

    rows = change_rows(entry, {}, tz=datetime.UTC)

    assert ("field", "—", "Field 3") in rows
    assert ("scheduled start", "—", "Wed 3 Mar 13:00 UTC") in rows
    assert ("version", "2", "3") in rows
    assert ("referees", "—", "1: main, 2: assistant") in rows
    assert entry.changes["version"] == [2, 3]  # the stored entry is left as it is


def _created_entry_with_non_text_values_summarises(tournament, stage):
    match = MatchFactory(stage=stage)
    entry = log_change(
        match,
        action=LogEntry.Action.CREATE,
        changes={"version": ["None", 0], "referees": ["None", {"4": "main"}]},
    )

    # The dict used to fail the empty-value check; links are left out of summaries anyway.
    assert snapshot_rows(entry, {}, tz=datetime.UTC) == [("version", "0")]


def _entry_with_non_text_values_renders_on_page_and_csv(host_client, tournament, stage):
    tournament.timezone = "UTC"
    tournament.save(update_fields=["timezone"])
    _schedule_entry(stage, tournament)

    response = host_client.get(activity_url(tournament))

    assert response.status_code == 200
    html = response.content.decode()
    assert '<span class="diff-old">2</span> → <span class="diff-new">3</span>' in html
    assert '<span class="diff-new">1: main, 2: assistant</span>' in html
    (_, row) = _csv_rows(host_client.get(activity_url(tournament, "activity_csv")))
    assert "version: 2 → 3" in row[5]


def _entry_auditlog_cannot_display_falls_back_to_raw_values(host_client, tournament, team):
    LogEntry.objects.all().delete()
    entry = log_team(team, changes={"name": ["Old", "New"]})
    # Not an old/new pair, and on a model that no longer exists.
    gone = ContentType.objects.create(app_label="core", model="retiredthing")
    LogEntry.objects.filter(pk=entry.pk).update(content_type=gone, changes={"name": 7})

    response = host_client.get(activity_url(tournament))

    assert response.status_code == 200
    assert '<span class="diff-new">7</span>' in response.content.decode()


def _run(steps, fixtures):
    """Each step starts from an empty log; the tournament, its team and the clients are shared."""
    for step in steps:
        LogEntry.objects.all().delete()
        UserPreference.objects.all().delete()  # the page restores the last filters
        names = inspect.signature(step).parameters
        step(**{name: fixtures[name] for name in names})


def test_the_list_scopes_filters_and_labels_the_entries(
    host_client, client_for, tournament, team, host
):
    # The deleted team goes last: the steps before use it.
    steps = [
        _host_sees_only_own_tournament,
        _filters_by_actor_kind_and_dates,
        _foreign_ids_in_filter_ignored,
        _garbage_filter_values_are_ignored,
        _oversized_ids_in_filter_are_ignored,
        _referee_app_label,
        _system_label_without_actor,
        _update_shows_old_and_new_values,
        _pre_launch_entries_hidden,
        _deleted_actor_falls_back_to_stored_email,
        _sidebar_link_only_for_hosts,
        _download_link_keeps_the_filters,
        _deleted_team_still_listed,
    ]
    _run(steps, locals())


def test_the_csv_matches_the_page_and_stays_bounded(
    host_client, tournament, team, host, django_assert_max_num_queries
):
    steps = [
        _csv_matches_filtered_rows,
        _csv_neutralises_spreadsheet_formulas,
        _csv_is_not_paged,
        _list_and_csv_query_counts_are_bounded,
        _csv_lists_readable_values_for_created_and_deleted_rows,
        _created_row_summarises_values_and_deleted_row_shows_dash,
        _created_referee_summary_skips_tournament,
    ]
    _run(steps, locals())


def test_changes_render_as_text_on_the_page_and_in_the_csv(host_client, tournament, team):
    league = team.league
    stage = StageFactory(league=league)
    steps = [
        _update_rows_leave_out_auto_timestamps,
        _field_league_link_changes_render_on_page_and_csv,
        _reverse_side_link_changes_render,
        _change_rows_follow_model_field_order_not_storage_order,
        _change_rows_read_non_text_values,
        _created_entry_with_non_text_values_summarises,
        _entry_with_non_text_values_renders_on_page_and_csv,
        _entry_auditlog_cannot_display_falls_back_to_raw_values,
        _a_run_of_daily_digest_entries_folds_into_one_closed_row,
        _blank_values_show_as_dashes,
        _csv_safe_guards_formula_prefixes,
        _when_renders_in_tournament_time_zone,
        _datetime_diffs_render_in_tournament_time_zone,
        _extreme_dates_are_no_bound,
    ]
    _run(steps, locals())
