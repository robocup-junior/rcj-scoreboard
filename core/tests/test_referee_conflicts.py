"""Referee conflicts of interest in the app (#382): list, add, remove, host-only reason."""

import threading
import time

import pytest
from auditlog.models import LogEntry
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core.activity.audit import REDACTED
from core.forms.referee import conflict_team_choices
from core.models import Tournament
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from core.tests.person_page_helpers import person_page_data, person_url, post_person_page
from soccer.models import Referee, RefereeTeamConflict
from soccer.schedule import autoplace as scheduling
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
)
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access, make_caller

pytestmark = pytest.mark.django_db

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


def _teams(referee):
    return set(referee.conflicts.values_list("team__name", flat=True))


def _entries(**filters):
    return LogEntry.objects.get_for_model(RefereeTeamConflict).filter(**filters).order_by("pk")


# --- add and remove ------------------------------------------------------------------------


def test_the_referee_card_adds_and_removes_conflicts(
    host_client, tour, referee, alpha, beta, conflict
):
    response = post_person_page(host_client, tour, referee.person, {"conflict_teams": [beta.pk]})
    assert response.status_code == 302
    assert _teams(referee) == {"Beta"}

    response = post_person_page(host_client, tour, referee.person, {"conflict_teams": []})
    assert response.status_code == 302
    assert _teams(referee) == set()


def test_the_referee_card_keeps_a_kept_conflicts_reason(host_client, tour, referee, conflict, beta):
    post_person_page(
        host_client, tour, referee.person, {"conflict_teams": [conflict.team_id, beta.pk]}
    )
    conflict.refresh_from_db()
    assert conflict.reason == SECRET


def test_form_offers_only_this_tournaments_soccer_teams(host_client, tour, referee, alpha):
    rescue = LeagueFactory(tournament=tour, league_type="rescue", name="Rescue Line")
    rescue_team = TeamFactory(league=rescue, name="Rescuers")
    foreign_team = TeamFactory(name="Elsewhere")
    page = host_client.get(_page_url(tour, referee)).content.decode()
    assert "Alpha" in page and "Infrared" in page
    assert "Rescuers" not in page and "Elsewhere" not in page

    for team in (rescue_team, foreign_team):
        response = post_person_page(
            host_client, tour, referee.person, {"conflict_teams": [team.pk]}
        )
        assert response.status_code == 400
    assert not RefereeTeamConflict.objects.exists()


def test_the_referee_card_marks_conflicts_with_a_reason_and_says_unticking_deletes_it(
    client_for, tour, referee, conflict, beta
):
    RefereeTeamConflictFactory(referee=referee, team=beta, reason="")
    page = client_for("soccer.committee").get(_page_url(tour, referee))
    body = page.content.decode()
    assert "Alpha (reason recorded)" in body
    assert "Beta (reason recorded)" not in body
    assert SECRET not in body
    assert "Unticking a team removes its conflict and deletes its reason too." in body


def test_conflict_of_another_referee_is_404(host_client, tour, referee, conflict):
    other = RefereeFactory(tournament=tour)
    url = _url("referee_conflict_reason", tour, pk=other.pk, cid=conflict.pk)
    assert host_client.get(url).status_code == 404


def _assigned(referee, match):
    return match.match_referees.filter(referee=referee).exists()


def test_a_conflict_with_an_upcoming_assignment_asks_then_unassigns(
    host_client, tour, league, referee, alpha, beta
):
    stage = StageFactory(league=league)
    match = scheduled_match(stage, home_team=alpha, away_team=beta)
    played = scheduled_match(stage, start=at(tour, 11), home_team=alpha)
    MatchRefereeFactory(match=match, referee=referee)
    MatchRefereeFactory(match=played, referee=referee)
    with unlogged_writes("test data: a played match"):
        type(played).objects.filter(pk=played.pk).update(status="completed")
    url = _page_url(tour, referee)
    data = person_page_data(referee.person, {"conflict_teams": [alpha.pk], "leagues": [league.pk]})

    response = host_client.post(url, data)

    assert response.status_code == 200
    page = response.content.decode()
    assert "Ada Lovelace is assigned to 1 upcoming match of the selected teams." in page
    assert match.code in page and played.code not in page
    assert f'name="unassign_matches" id="id_unassign_matches" value="{match.pk}"' in page
    assert not RefereeTeamConflict.objects.exists()
    assert _assigned(referee, match)

    # Saving the confirm step without the tick asks again.
    response = host_client.post(url, {**data, "unassign_step": "1"})
    assert response.status_code == 200
    assert b"Tick the box to unassign them" in response.content
    assert not RefereeTeamConflict.objects.exists()

    response = host_client.post(url, {**data, "unassign_step": "1", "unassign_matches": match.pk})

    assert response.status_code == 302
    assert _teams(referee) == {"Alpha"}
    assert not _assigned(referee, match)
    assert _assigned(referee, played)  # played matches keep their referee
    match.refresh_from_db()
    page = host_client.get(
        reverse("soccer:match_edit", kwargs={"slug": tour.slug, "number": match.number})
    ).content.decode()
    assert "Needs a referee." in page


def test_a_confirm_only_post_links_no_account(host_client, tour, league, referee, alpha, beta):
    """The first post saves nothing, not even the person's new e-mail and its account."""
    from django.core import mail

    from core.tests.factories import UserFactory

    UserFactory(email="ada@example.test")
    match = scheduled_match(StageFactory(league=league), home_team=alpha, away_team=beta)
    MatchRefereeFactory(match=match, referee=referee)
    url = _page_url(tour, referee)
    data = person_page_data(
        referee.person,
        {"conflict_teams": [alpha.pk], "leagues": [league.pk]},
        email="ada@example.test",
        link_account="on",
    )

    response = host_client.post(url, data)

    assert response.status_code == 200  # asks to confirm the unassignment
    referee.person.refresh_from_db()
    assert referee.person.user_id is None
    assert referee.person.email != "ada@example.test"
    assert mail.outbox == []

    response = host_client.post(url, {**data, "unassign_step": "1", "unassign_matches": match.pk})

    assert response.status_code == 302
    referee.person.refresh_from_db()
    assert referee.person.user.email == "ada@example.test"
    assert _teams(referee) == {"Alpha"}


def test_a_match_assigned_after_the_confirm_page_asks_again(
    host_client, tour, league, referee, alpha
):
    stage = StageFactory(league=league)
    first = scheduled_match(stage, home_team=alpha)
    second = scheduled_match(stage, start=at(tour, 11), away_team=alpha)
    MatchRefereeFactory(match=first, referee=referee)
    MatchRefereeFactory(match=second, referee=referee)  # landed after the page was drawn
    url = _page_url(tour, referee)
    data = person_page_data(referee.person, {"conflict_teams": [alpha.pk]})

    response = host_client.post(
        url, {**data, "unassign_step": "1", "unassign_matches": str(first.pk)}
    )

    assert response.status_code == 200
    assert f'value="{first.pk},{second.pk}"'.encode() in response.content
    assert not RefereeTeamConflict.objects.exists()
    assert _assigned(referee, first) and _assigned(referee, second)


# --- who sees what -------------------------------------------------------------------------


def test_reason_edit_is_host_only(client_for, tour, referee, conflict):
    url = _url("referee_conflict_reason", tour, pk=referee.pk, cid=conflict.pk)
    assert_access(
        client_for,
        url,
        anon="login",
        referee=403,
        host=200,
        region_admin=200,
        **{"soccer.committee": 403},
    )
    assert_access(client_for, url, method="post", data={"reason": "x"}, **{"soccer.committee": 403})
    conflict.refresh_from_db()
    assert conflict.reason == SECRET

    response = client_for("host").post(url, {"reason": "Coached them last season"})
    assert response.status_code == 302
    conflict.refresh_from_db()
    assert conflict.reason == "Coached them last season"


def test_the_page_shows_the_reason_to_hosts_only(client_for, tour, referee, conflict, beta):
    url = _url("referee_detail", tour, pk=referee.pk)
    page_url = _page_url(tour, referee)
    host_page = client_for("host").get(page_url).content.decode()
    assert "Conflicts of interest" in host_page
    assert SECRET in host_page
    assert "(organizers and admins)" in host_page
    assert _url("referee_conflict_reason", tour, pk=referee.pk, cid=conflict.pk) in host_page

    committee_page = client_for("soccer.committee").get(page_url).content.decode()
    assert "Alpha" in committee_page  # the conflict itself is listed
    assert SECRET not in committee_page
    assert 'name="reason"' not in committee_page
    assert "/reason/" not in committee_page

    for role in ("anon", "viewer", "referee"):
        page = client_for(role).get(url).content.decode()
        assert "Conflicts of interest" not in page
        assert SECRET not in page


def test_referee_list_shows_a_conflict_count_to_managers(client_for, tour, referee, conflict, beta):
    RefereeTeamConflictFactory(referee=referee, team=beta)
    for _ in range(3):  # windows must not multiply the conflict count, nor the reverse
        referee.person.availability.create(starts_at=at(tour, 9), ends_at=at(tour, 12))
    response = client_for("soccer.committee").get(_url("referee_list", tour))
    [row] = response.context["referees"]
    assert (row.conflict_count, row.availability_count) == (2, 3)
    assert b">Conflicts</th>" in response.content

    public = client_for("anon").get(_url("referee_list", tour))
    assert b">Conflicts</th>" not in public.content


# --- assignment never picks a conflicted referee --------------------------------------------


def test_a_conflict_added_in_the_app_steers_auto_place(host_client, tour, league):
    stage = StageFactory(league=league)
    open_field(tour)
    preferred = eligible_referee(league, experience_level=5)
    fallback = eligible_referee(league, experience_level=4)
    match = pending_match(stage)
    response = post_person_page(
        host_client, tour, preferred.person, {"conflict_teams": [match.away_team_id]}
    )
    assert response.status_code == 302

    assert scheduling.autoplace_stage(stage, n_referees_per_match=1).placed_count == 1
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [fallback.pk]


# --- audit log and archive lock -------------------------------------------------------------


def test_each_conflict_change_is_logged_with_its_actor_and_no_reason(
    tour, referee, alpha, beta, client
):
    host = make_caller("host", tour)
    client.force_login(host)
    post_person_page(client, tour, referee.person, {"conflict_teams": [alpha.pk, beta.pk]})
    row = referee.conflicts.get(team=alpha)
    client.post(
        _url("referee_conflict_reason", tour, pk=referee.pk, cid=row.pk), {"reason": "Other"}
    )
    post_person_page(client, tour, referee.person, {"conflict_teams": [beta.pk]})  # drops Alpha
    post_person_page(client, tour, referee.person, {"conflict_teams": []})  # drops Beta

    entries = list(_entries())
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.DELETE,
        LogEntry.Action.DELETE,
    ]
    assert {entry.actor_id for entry in entries} == {host.pk}
    assert {entry.additional_data["tournament_id"] for entry in entries} == {tour.pk}
    for entry in entries:
        assert SECRET not in str(entry.changes) and "Other" not in str(entry.changes)
    assert REDACTED in str(entries[2].changes_dict["reason"])


@pytest.mark.parametrize(
    "name, data",
    [
        ("referee_conflict_reason", {"reason": "x"}),
        ("person_edit", "form"),
    ],
)
def test_archived_tournament_locks_conflict_writes(
    host_client, tour, referee, conflict, beta, name, data
):
    kwargs = {"pk": referee.person_id if name == "person_edit" else referee.pk}
    if name == "referee_conflict_reason":
        kwargs["cid"] = conflict.pk
    if data == "form":
        data = person_page_data(referee.person, {"conflict_teams": [beta.pk]})
    tour.is_archived = True
    tour.save()

    response = host_client.post(_url(name, tour, **kwargs), data)

    assert response.status_code == 423
    assert list(referee.conflicts.values_list("team_id", "reason")) == [(conflict.team_id, SECRET)]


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


def test_referee_form_filters_teams_by_name_league_or_school(host_client, tour, referee, league):
    TeamFactory(league=league, name="Gamma", organizations=["Lindenschule"])
    html = host_client.get(_page_url(tour, referee)).content.decode()
    assert 'data-search-label="Find a team or school"' in html
    assert "data-conflict-list" in html
    assert "Gamma (Lindenschule)" in html


def test_conflict_list_shows_school_and_region_in_brackets_when_set(
    host_client, tour, referee, league
):
    TeamFactory(league=league, name="Delta", organizations=["Lindenschule"], regions=["germany"])
    TeamFactory(league=league, name="Eta", regions=["austria"])
    TeamFactory(
        league=league,
        name="Theta",
        organizations=["Nordschule", "Robo Club"],
        regions=["germany", "austria"],
    )
    TeamFactory(league=league, name="Iota")
    labels = dict(option for _group, options in conflict_team_choices(tour) for option in options)
    assert sorted(labels.values()) == [
        "Delta (Lindenschule, Germany)",
        "Eta (Austria)",
        "Iota",
        "Theta (Nordschule; Robo Club, Germany, Austria)",
    ]
    html = host_client.get(_page_url(tour, referee)).content.decode()
    assert "Delta (Lindenschule, Germany)" in html


def test_volunteer_conflict_list_shows_neither_school_nor_region(tour, league):
    TeamFactory(league=league, name="Delta", organizations=["Lindenschule"], regions=["germany"])
    choices = conflict_team_choices(tour, schools=False)
    assert [label for _group, options in choices for _pk, label in options] == ["Delta"]
