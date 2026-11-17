"""The team portal's layout: tabs, Overview, Documents, Files (New is per person), Schedule, and
"""The team portal's layout: tabs, Overview, Submissions, Handouts (New is per person), Schedule, and
View as team without the staff sidebar."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import UserPreference
from core.tests.factories import (
    StageFactory,
    TeamFactory,
    TournamentFactory,
    add_member,
    make_rescue_league,
)
from documents.models import Document, Submission
from documents.tests.factories import (
    REQUIRED_TEXT_QUESTION,
    CabinetFileFactory,
    DocumentFactory,
    SubmissionFactory,
    team_contact,
)
from rescue.tests.factories import RESCUE_STAGE_TYPE_LINE, RescueRunFactory

pytestmark = pytest.mark.django_db

BLOCKS = [{"block_id": "b1", "title": "Robot", "questions": [REQUIRED_TEXT_QUESTION]}]


@pytest.fixture
def team():
    tournament = TournamentFactory()
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="Poster", requirement="required", blocks=BLOCKS)
    DocumentFactory(league=team.league, name="Video", requirement="optional", blocks=BLOCKS)
    return team


def _url(team, name, **extra):
    kwargs = {"slug": team.league.tournament.slug, "team_pk": team.pk} | extra
    return reverse(f"portal:{name}", kwargs=kwargs)


def _html(client, team, name):
    response = client.get(_url(team, name))
    assert response.status_code == 200
    return response.content.decode()


def test_every_tab_shows_the_four_tabs_in_order(client, team):
    client.force_login(team_contact(team))
    for name in ("home", "documents", "files", "schedule"):
        html = _html(client, team, name)
        positions = [
            html.index(f">{label}</a>") for label in ("Overview", "Documents", "Files", "Schedule")
        ]
        assert positions == sorted(positions), name


def test_overview_counts_submitted_required_documents(client, team):
    client.force_login(team_contact(team))
    html = _html(client, team, "home")
    assert "0 of 1 submitted" in html and "Poster" in html and "Start" in html
    assert "Video" in html and "Optional" in html

    poster = Document.objects.get(league=team.league, name="Poster")
    SubmissionFactory(
        team=team, document=poster, answers={"q_text": "x"}, submitted_at=timezone.now()
    )
    html = _html(client, team, "home")
    assert "1 of 1 submitted" in html and "Handed in" in html


def test_a_draft_does_not_count_as_submitted(client, team):
    poster = Document.objects.get(league=team.league, name="Poster")
    Submission.objects.create(team=team, document=poster, answers={"q_text": "x"})
    client.force_login(team_contact(team))
    html = _html(client, team, "home")
    assert "0 of 1 submitted" in html and "Continue" in html


def test_overview_lists_upcoming_events(client, team):
    stage = StageFactory(league=team.league, league_app="rescue", stage_type=RESCUE_STAGE_TYPE_LINE)
    RescueRunFactory(stage=stage, team=team, start_time=timezone.now() + timedelta(hours=2))
    client.force_login(team_contact(team))
    html = _html(client, team, "home")
    assert "Coming up" in html and "Rescue run" in html


def test_documents_rows_show_the_status(client, team):
    poster = Document.objects.get(league=team.league, name="Poster")
    Submission.objects.create(team=team, document=poster, answers={"q_text": "x"})
    client.force_login(team_contact(team))
    html = _html(client, team, "documents")
    assert "Poster" in html and "Video" in html
    assert "In progress" in html and "Missing" in html


def test_an_on_time_hand_in_is_not_called_overdue_after_the_deadline(client, team):
    poster = Document.objects.get(league=team.league, name="Poster")
    poster.late_policy = Document.LatePolicy.ACCEPT_LATE
    poster.default_deadline = timezone.now() - timedelta(days=1)
    poster.save()
    SubmissionFactory(
        team=team,
        document=poster,
        answers={"q_text": "x"},
        submitted_at=timezone.now() - timedelta(days=2),
    )
    client.force_login(team_contact(team))
    html = _html(client, team, "documents")
    assert "Handed in" in html
    assert "late hand-ins are accepted" not in html
    assert "changes are marked late" in html


def test_files_are_newest_first_and_new_is_per_person(client, team):
    tournament = team.league.tournament
    old = CabinetFileFactory(tournament=tournament, team=team, original_name="old.pdf")
    CabinetFileFactory(tournament=tournament, team=team, original_name="new.pdf")
    old.created_at = timezone.now() - timedelta(days=2)
    old.save()
    first, second = team_contact(team), team_contact(team)

    client.force_login(first)
    assert "2 new files" in _html(client, team, "home")
    html = _html(client, team, "files")
    assert html.index("new.pdf") < html.index("old.pdf")
    assert html.count(">New<") == 2
    assert "new file" not in _html(client, team, "home")
    assert ">New<" not in _html(client, team, "files")

    client.force_login(second)
    assert "2 new files" in _html(client, team, "home")

    CabinetFileFactory(tournament=tournament, team=team, original_name="later.pdf")
    client.force_login(first)
    assert "1 new file" in _html(client, team, "home")


def test_view_as_team_has_the_banner_and_no_staff_sidebar(client, team):
    client.force_login(add_member(team.league.tournament, "host"))
    for name in ("home", "documents", "files", "schedule"):
        html = _html(client, team, name)
        assert "data-view-as-banner" in html, name
        assert "side-section" not in html, name
        assert 'id="app-sidebar"' not in html, name


def test_a_first_visit_shows_every_file_as_new(client, team):
    CabinetFileFactory(tournament=team.league.tournament, team=team)
    client.force_login(team_contact(team))
    assert _html(client, team, "files").count(">New<") == 1


def test_new_is_kept_per_team_for_a_contact_of_two_teams(client, team):
    other = TeamFactory(league=team.league, name="Beta")
    CabinetFileFactory(tournament=team.league.tournament, team=team)
    CabinetFileFactory(tournament=team.league.tournament, team=other)
    user = team_contact(team)
    other.contacts.create(email=user.email, kind="mentor")
    client.force_login(user)
    _html(client, team, "files")
    assert "new file" not in _html(client, team, "home")
    assert "1 new file" in _html(client, other, "home")


def test_view_as_team_and_an_archived_tournament_leave_no_mark(client, team):
    CabinetFileFactory(tournament=team.league.tournament, team=team)
    client.force_login(add_member(team.league.tournament, "host"))
    _html(client, team, "files")
    assert not UserPreference.objects.filter(key__startswith="portal_files_seen").exists()

    contact = team_contact(team)
    tournament = team.league.tournament
    tournament.is_archived = True
    tournament.save()
    client.force_login(contact)
    _html(client, team, "files")
    assert not UserPreference.objects.filter(key__startswith="portal_files_seen").exists()
