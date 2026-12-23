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
    team_contact,
)
from rescue.tests.factories import RESCUE_STAGE_TYPE_LINE, RescueRunFactory
from tests.world import module_world

pytestmark = pytest.mark.django_db

BLOCKS = [{"block_id": "b1", "title": "Robot", "questions": [REQUIRED_TEXT_QUESTION]}]


def build():
    tournament = TournamentFactory()
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="Poster", requirement="required", blocks=BLOCKS)
    DocumentFactory(league=team.league, name="Video", requirement="optional", blocks=BLOCKS)
    return team


world = module_world(build)


@pytest.fixture
def team(world):
    return world


def _url(team, name, **extra):
    kwargs = {"slug": team.league.tournament.slug, "team_pk": team.pk} | extra
    return reverse(f"portal:{name}", kwargs=kwargs)


def _html(client, team, name):
    response = client.get(_url(team, name))
    assert response.status_code == 200
    return response.content.decode()


def test_the_portal_tabs_overview_and_submissions_follow_the_teams_hand_ins(client, team):
    client.force_login(team_contact(team))
    for name in ("home", "documents", "files"):
        html = _html(client, team, name)
        positions = [
            html.index(f">{label}</a>") for label in ("Overview", "Submissions", "Handouts")
        ]
        assert positions == sorted(positions), name
        assert ">Schedule</a>" not in html, name

    html = _html(client, team, "home")
    assert "0 of 1 submitted" in html and "Poster" in html and "Start" in html
    assert "Video" in html and "Optional" in html

    poster = Document.objects.get(league=team.league, name="Poster")
    draft = Submission.objects.create(team=team, document=poster, answers={"q_text": "x"})
    html = _html(client, team, "home")
    assert "0 of 1 submitted" in html and "Continue" in html, "a draft is not submitted"
    html = _html(client, team, "documents")
    assert "Poster" in html and "Video" in html
    assert "In progress" in html and "Missing" in html

    poster.late_policy = Document.LatePolicy.ACCEPT_LATE
    poster.default_deadline = timezone.now() - timedelta(days=1)
    poster.save()
    draft.submitted_at = timezone.now() - timedelta(days=2)
    draft.save()
    html = _html(client, team, "home")
    assert "1 of 1 submitted" in html and "Handed in" in html
    html = _html(client, team, "documents")
    assert "Handed in" in html
    assert "late hand-ins are accepted" not in html, "an on-time hand-in is not overdue"
    assert "changes are marked late" in html

    stage = StageFactory(
        league=team.league, league_app="rescue", stage_type=RESCUE_STAGE_TYPE_LINE, status="open"
    )
    RescueRunFactory(stage=stage, team=team, start_time=timezone.now() + timedelta(hours=2))
    html = _html(client, team, "home")
    assert "Coming up" in html and "Rescue run" in html

    client.force_login(add_member(team.league.tournament, "host"))
    for name in ("home", "documents", "files"):
        html = _html(client, team, name)
        assert "data-view-as-banner" in html, name
        assert "side-section" not in html, name
        assert 'id="app-sidebar"' not in html, name


def test_files_are_newest_first_and_new_is_kept_per_person_and_per_team(client, team):
    tournament = team.league.tournament
    old = CabinetFileFactory(tournament=tournament, team=team, original_name="old.pdf")
    CabinetFileFactory(tournament=tournament, team=team, original_name="new.pdf")
    old.created_at = timezone.now() - timedelta(days=2)
    old.save()
    first, second = team_contact(team), team_contact(team)

    client.force_login(first)
    assert "2 new files" in _html(client, team, "home"), "a first visit shows every file as new"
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

    other = TeamFactory(league=team.league, name="Beta")
    CabinetFileFactory(tournament=tournament, team=other)
    other.contacts.create(email=first.email, kind="mentor")
    _html(client, team, "files")
    assert "new file" not in _html(client, team, "home")
    assert "1 new file" in _html(client, other, "home"), "new is kept per team"

    UserPreference.objects.filter(key__startswith="portal_files_seen").delete()
    client.force_login(add_member(tournament, "host"))
    _html(client, team, "files")
    assert not UserPreference.objects.filter(key__startswith="portal_files_seen").exists()
    tournament.is_archived = True
    tournament.save()
    client.force_login(second)
    _html(client, team, "files")
    assert not UserPreference.objects.filter(key__startswith="portal_files_seen").exists()
