"""Referee conflicts of interest in the app (#382): list, add, remove, host-only reason."""

import threading
import time

import pytest
from auditlog.models import LogEntry
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core.activity.audit import REDACTED
from core.forms.referee import RefereeCardForm, conflict_team_choices
from core.models import OutboundEmail, Tournament
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from core.tests.person_page_helpers import person_page_data, person_url, post_person_page
from soccer.models import Referee, RefereeTeamConflict
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from soccer.tests.scheduling_helpers import at, scheduled_match
from tests.audit_guard import unlogged_writes

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

SECRET = "Sibling of the goalkeeper"


def _url(name, tour, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tour.slug, **kwargs})


@pytest.fixture
def tour(public_tournament):
    return public_tournament


@pytest.fixture
def league(tour):
    return LeagueFactory(tournament=tour, abbrev="IR", name="Infrared")


@pytest.fixture
def alpha(league):
    return TeamFactory(league=league, name="Alpha")


@pytest.fixture
def beta(league):
    return TeamFactory(league=league, name="Beta")


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour, person__first_name="Ada", person__last_name="Lovelace")


@pytest.fixture
def conflict(referee, alpha):
    return RefereeTeamConflictFactory(referee=referee, team=alpha, reason=SECRET)


def _page_url(tour, referee):
    """The one page of the referee: their person's page."""
    return person_url(tour, referee.person)


def _save(client, tour, person, card=None):
    """Save the person's page with a changed card, without opening it first: these tests do not
    depend on the page's stale-page tokens."""
    return client.post(person_url(tour, person), person_page_data(person, card))


def _teams(referee):
    return set(referee.conflicts.values_list("team__name", flat=True))


def _entries(**filters):
    return LogEntry.objects.get_for_model(RefereeTeamConflict).filter(**filters).order_by("pk")


def _assigned(referee, match):
    return match.match_referees.filter(referee=referee).exists()


# --- add and remove ------------------------------------------------------------------------


def test_the_person_page_offers_soccer_teams_and_logs_each_conflict_change(
    host_client, host, tour, referee, alpha, beta, league
):
    for name, kwargs in (
        ("Gamma", {"organizations": ["Lindenschule"]}),
        ("Delta", {"organizations": ["Lindenschule"], "regions": ["germany"]}),
        ("Eta", {"regions": ["austria"]}),
        (
            "Theta",
            {"organizations": ["Nordschule", "Robo Club"], "regions": ["germany", "austria"]},
        ),
    ):
        TeamFactory(league=league, name=name, **kwargs)
    rescue = LeagueFactory(tournament=tour, league_type="rescue", name="Rescue Line")
    rescue_team = TeamFactory(league=rescue, name="Rescuers")
    foreign_team = TeamFactory(name="Elsewhere")
    page = host_client.get(_page_url(tour, referee)).content.decode()
    assert "Alpha" in page and "Infrared" in page
    assert "Rescuers" not in page and "Elsewhere" not in page
    assert 'data-search-label="Find a team or school"' in page and "data-conflict-list" in page
    labels = dict(option for _group, options in conflict_team_choices(tour) for option in options)
    assert sorted(labels.values()) == [
        "Alpha",
        "Beta",
        "Delta (Lindenschule, Germany)",
        "Eta (Austria)",
        "Gamma (Lindenschule)",
        "Theta (Nordschule; Robo Club, Germany, Austria)",
    ]
    assert "Delta (Lindenschule, Germany)" in page
    # A volunteer's list shows neither school nor region.
    plain = conflict_team_choices(tour, schools=False)
    assert "Delta" in [label for _group, options in plain for _pk, label in options]
    assert not any("(" in label for _group, options in plain for _pk, label in options)
    # A forged id of a Rescue team or of another tournament is no choice (the form refuses it).
    for team in (rescue_team, foreign_team):
        data = {"referee-active": True, "referee-conflict_teams": [team.pk]}
        form = RefereeCardForm(data=data, tournament=tour, instance=referee)
        assert "conflict_teams" in form.errors, team.name

    response = _save(host_client, tour, referee.person, {"conflict_teams": [alpha.pk]})
    assert response.status_code == 302
    assert _teams(referee) == {"Alpha"}
    row = referee.conflicts.get(team=alpha)
    host_client.post(
        _url("referee_conflict_reason", tour, pk=referee.pk, cid=row.pk), {"reason": SECRET}
    )
    # A kept conflict keeps its reason when the card saves it again.
    _save(host_client, tour, referee.person, {"conflict_teams": [alpha.pk, beta.pk]})
    row.refresh_from_db()
    assert row.reason == SECRET
    assert _teams(referee) == {"Alpha", "Beta"}
    response = _save(host_client, tour, referee.person, {"conflict_teams": []})
    assert response.status_code == 302
    assert _teams(referee) == set()

    entries = list(_entries())
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.CREATE,
        LogEntry.Action.DELETE,
        LogEntry.Action.DELETE,
    ]
    assert {entry.actor_id for entry in entries} == {host.pk}
    assert {entry.additional_data["tournament_id"] for entry in entries} == {tour.pk}
    for entry in entries:
        assert SECRET not in str(entry.changes)
    assert REDACTED in str(entries[1].changes_dict["reason"])


@pytest.mark.sweep
def test_a_conflict_with_an_upcoming_assignment_asks_then_unassigns(
    host_client, tour, league, referee, alpha, beta
):
    UserFactory(email="ada@example.test")
    stage = StageFactory(league=league)
    match = scheduled_match(stage, home_team=alpha, away_team=beta)
    played = scheduled_match(stage, start=at(tour, 11), home_team=alpha)
    MatchRefereeFactory(match=match, referee=referee)
    MatchRefereeFactory(match=played, referee=referee)
    with unlogged_writes("test data: a played match"):
        type(played).objects.filter(pk=played.pk).update(status="completed")
    url = _page_url(tour, referee)
    data = person_page_data(
        referee.person,
        {"conflict_teams": [alpha.pk], "leagues": [league.pk]},
        email="ada@example.test",
        link_account="on",
    )

    response = host_client.post(url, data)

    assert response.status_code == 200
    page = response.content.decode()
    assert "Ada Lovelace is assigned to 1 upcoming match of the selected teams." in page
    assert match.code in page and played.code not in page
    assert f'name="unassign_matches" id="id_unassign_matches" value="{match.pk}"' in page
    assert not RefereeTeamConflict.objects.exists()
    assert _assigned(referee, match)
    # The first post saves nothing, not even the person's new e-mail and its account.
    referee.person.refresh_from_db()
    assert referee.person.user_id is None
    assert referee.person.email != "ada@example.test"
    assert not OutboundEmail.objects.exists()

    # Saving the confirm step without the tick asks again.
    response = host_client.post(url, {**data, "unassign_step": "1"})
    assert response.status_code == 200
    assert b"Tick the box to unassign them" in response.content
    assert not RefereeTeamConflict.objects.exists()

    # A match assigned after the confirm page was drawn asks again, with it listed.
    later = scheduled_match(stage, start=at(tour, 12), away_team=alpha)
    MatchRefereeFactory(match=later, referee=referee)
    response = host_client.post(
        url, {**data, "unassign_step": "1", "unassign_matches": str(match.pk)}
    )
    assert response.status_code == 200
    assert f'value="{match.pk},{later.pk}"'.encode() in response.content
    assert not RefereeTeamConflict.objects.exists()
    assert _assigned(referee, match) and _assigned(referee, later)

    response = host_client.post(
        url, {**data, "unassign_step": "1", "unassign_matches": f"{match.pk},{later.pk}"}
    )

    assert response.status_code == 302
    assert _teams(referee) == {"Alpha"}
    assert not _assigned(referee, match) and not _assigned(referee, later)
    assert _assigned(referee, played)  # played matches keep their referee
    referee.person.refresh_from_db()
    assert referee.person.user.email == "ada@example.test"


# --- who sees what -------------------------------------------------------------------------


@pytest.mark.sweep
def test_the_reason_is_the_hosts_and_the_list_counts_conflicts(
    client_for, tour, referee, conflict, beta
):
    RefereeTeamConflictFactory(referee=referee, team=beta, reason="")
    url = _url("referee_detail", tour, pk=referee.pk)
    page_url = _page_url(tour, referee)
    host_page = client_for("host").get(page_url).content.decode()
    assert "Conflicts of interest" in host_page
    assert SECRET in host_page
    assert _url("referee_conflict_reason", tour, pk=referee.pk, cid=conflict.pk) in host_page

    committee_page = client_for("soccer.committee").get(page_url).content.decode()
    assert "Alpha (reason recorded)" in committee_page  # the conflict is listed, not its reason
    assert "Beta (reason recorded)" not in committee_page
    assert SECRET not in committee_page
    assert 'name="reason"' not in committee_page
    assert "/reason/" not in committee_page

    page = client_for("referee").get(url).content.decode()  # the lowest caller that opens it
    assert "Conflicts of interest" not in page
    assert SECRET not in page

    for _ in range(3):  # windows must not multiply the conflict count, nor the reverse
        referee.person.availability.create(starts_at=at(tour, 9), ends_at=at(tour, 12))
    response = client_for("soccer.committee").get(_url("referee_list", tour))
    row = next(r for r in response.context["referees"] if r.pk == referee.pk)
    assert (row.conflict_count, row.availability_count) == (2, 3)
    assert b">Conflicts</th>" in response.content
    public = client_for("anon").get(_url("referee_list", tour))
    assert b">Conflicts</th>" not in public.content

    # Only a host edits the reason (the route's access is in the access matrix).
    reason_url = _url("referee_conflict_reason", tour, pk=referee.pk, cid=conflict.pk)
    assert client_for("soccer.committee").post(reason_url, {"reason": "x"}).status_code == 403
    conflict.refresh_from_db()
    assert conflict.reason == SECRET
    other = RefereeFactory(tournament=tour)
    other_url = _url("referee_conflict_reason", tour, pk=other.pk, cid=conflict.pk)
    assert client_for("host").get(other_url).status_code == 404  # a conflict of another referee
    response = client_for("host").post(reason_url, {"reason": "Coached them last season"})
    assert response.status_code == 302
    conflict.refresh_from_db()
    assert conflict.reason == "Coached them last season"

    # An archived tournament locks both writes.
    tour.is_archived = True
    tour.save()
    form = person_page_data(referee.person, {"conflict_teams": [beta.pk]})
    for target, data in ((reason_url, {"reason": "x"}), (page_url, form)):
        assert client_for("host").post(target, data).status_code == 423, target
    assert list(referee.conflicts.filter(team=conflict.team).values_list("reason", flat=True)) == [
        "Coached them last season"
    ]


# --- audit log and archive lock -------------------------------------------------------------


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
def test_referee_edit_locks_the_tournament_before_the_referee(host_client, tour, referee, beta):
    """The CSV import locks the tournament, then the referee: an edit must take them in that order.

    Saving the referee first would hold its row while waiting for the tournament, and an
    import holding the tournament would then deadlock on that referee.
    """
    results = []

    def edit():
        try:
            response = post_person_page(
                host_client,
                tour,
                referee.person,
                {"conflict_teams": [beta.pk]},
                first_name="Edited",
            )
            results.append(response.status_code)
        finally:
            connection.close()

    with transaction.atomic():
        # What RefereeImportConfirmView.apply holds before it locks the referee rows.
        Tournament.objects.select_for_update().get(pk=tour.pk)
        thread = threading.Thread(target=edit)
        thread.start()
        deadline = time.monotonic() + 30
        with connection.cursor() as cursor:
            while time.monotonic() < deadline:
                cursor.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
                if cursor.fetchone()[0]:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the edit never waited for the tournament lock")
        try:
            Referee.objects.select_for_update(nowait=True).get(pk=referee.pk)
        except DatabaseError:
            pytest.fail("the edit locked the referee before the tournament")
    thread.join(timeout=10)
    assert results == [302]
    referee.person.refresh_from_db()
    assert referee.person.first_name == "Edited"
    assert _teams(referee) == {"Beta"}
