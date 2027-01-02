"""What organizers do on the Interviews page: add and edit a league's interview, assign
interviewers, read a team's scores and comments, and reopen a submitted score."""

import html
import json
import re
from urllib.parse import urlencode

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.tests.factories import staff_client
from interviews.models import Interview, InterviewAssignment, InterviewScore
from interviews.tests.factories import (
    InterviewFactory,
    InterviewTemplateFactory,
    interviewer_user,
    score_by_title,
)
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"interviews:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _settings(**changes):
    form = {
        "name": "Team interview",
        "description": "",
        "interviewers_per_team": "2",
        "duration_minutes": "15",
        "teams_per_interview": "1",
        "buffer_before_minutes": "0",
        "buffer_after_minutes": "0",
        "counts_toward_ranking": "on",
    }
    return {**form, **changes}


def _add_url(tournament, **query):
    return f"{_url('interview_add', tournament)}?{urlencode(query)}"


def test_organizer_adds_an_interview_empty_or_from_a_template_edits_it_and_cancels(
    organizer_client, tournament, league
):
    """The add flow of one league in order: the empty form is not saved until it is posted
    (cancel leaves nothing, a name is needed, a name is taken once); from a template it is named
    after it and made free; a template deleted before save is a form error; the saved interview
    is edited (settings and rubric), invalid settings are refused."""
    hub = organizer_client.get(_url("hub", tournament)).content.decode()
    assert ("", "An empty interview") in [(v, lb) for v, lb, _c in pick_rows(hub, "template")]
    assert "Add interview</button>" in hub and "+ New interview" not in hub

    nameless = organizer_client.get(_add_url(tournament, league=league.pk, name=" "))
    assert nameless.url.endswith(f"#league-{league.pk}")
    assert "Give the new interview a name." in organizer_client.get(nameless.url).content.decode()

    add = _add_url(tournament, league=league.pk, template="", name="Lab")
    page = organizer_client.get(add).content.decode()
    cancel = re.search(r'href="([^"]*)">Cancel</a>', page).group(1)
    organizer_client.get(html.unescape(cancel))
    assert 'value="Lab"' in page and cancel.endswith(f"#league-{league.pk}")
    assert re.search(rf'href="[^"]*league={league.pk}[^"]*tab=rubric"', page)  # Rubric tab keeps it
    assert not Interview.objects.exists()  # Add then Cancel: the league has no new interview

    response = organizer_client.post(add, _settings(name="Lab"))
    lab = Interview.objects.get(league=league)
    assert (lab.name, lab.review_blocks.count()) == ("Lab", 0)
    assert response.url.endswith(f"#league-{league.pk}")
    taken = organizer_client.get(_add_url(tournament, league=league.pk, name="lab"))
    assert "already has an interview called lab" in organizer_client.get(taken.url).content.decode()
    refused = organizer_client.post(add, _settings(name="lab"))
    assert refused.status_code == 400 and Interview.objects.count() == 1

    InterviewTemplateFactory(tournament=tournament, name="Lab talk")
    template = InterviewTemplateFactory(tournament=tournament, name="Poster talk")
    hub = organizer_client.get(_url("hub", tournament)).content.decode()
    assert (str(template.pk), "From template: Poster talk", False) in pick_rows(hub, "template")
    add = _add_url(tournament, league=league.pk, template=template.pk)
    page = organizer_client.get(add).content.decode()
    assert 'value="Poster talk"' in page and Interview.objects.count() == 1  # not saved yet
    organizer_client.post(add, _settings(name="Poster talk"))
    poster = Interview.objects.get(league=league, name="Poster talk")
    assert poster.template == template
    assert [b.title for b in poster.review_blocks.all()] == ["Robot", "Team"]
    assert "Poster talk" in organizer_client.get(_url("hub", tournament)).content.decode()
    assert 'value="Poster talk (2)"' in organizer_client.get(add).content.decode()

    rubric = [
        {
            "client_key": "talk",
            "title": "Talk",
            "weight": 1,
            "questions": [
                {"client_key": "clear", "title": "Clarity", "scale_least": 0, "scale_most": 5}
            ],
        }
    ]
    edit = _url("interview_edit", tournament, pk=poster.pk)
    response = organizer_client.post(
        edit,
        _settings(
            name="Poster talk",
            interviewers_per_team="3",
            mix_leagues="on",
            rubric_json=json.dumps(rubric),
        ),
    )
    assert response.status_code == 302
    poster.refresh_from_db()
    assert (poster.interviewers_per_team, poster.mix_leagues) == (3, True)
    assert [b.title for b in poster.review_blocks.all()] == ["Talk"]
    assert "Max 5 points" in organizer_client.get(_url("hub", tournament)).content.decode()
    invalid = organizer_client.post(edit, _settings(name="Poster talk", teams_per_interview="5"))
    assert invalid.status_code == 400
    assert "less than or equal to 4" in invalid.content.decode()
    poster.refresh_from_db()
    assert poster.teams_per_interview == 1

    # A template deleted before save gives a form error and keeps the input.
    gone = InterviewTemplateFactory(tournament=tournament, name="Gone talk")
    add = _add_url(tournament, league=league.pk, template=gone.pk)
    gone.delete()
    response = organizer_client.post(add, _settings(name="Gone talk", description="Typed"))
    page = response.content.decode()
    assert response.status_code == 400 and not Interview.objects.filter(name="Gone talk").exists()
    assert "The template was deleted; choose another or start empty." in page
    assert 'value="Gone talk"' in page and "Typed" in page
    action = html.unescape(re.search(r'id="document-config-form" action="([^"]*)"', page).group(1))
    organizer_client.post(action, _settings(name="Gone talk"))  # Save again: starts empty
    assert Interview.objects.get(league=league, name="Gone talk").template is None


def test_only_hosts_edit_a_template_for_everyone(organizer_client, host, tournament):
    template = InterviewTemplateFactory(tournament=tournament, name="Shared", audience="")
    edit = _url("template_edit", tournament, pk=template.pk)

    assert organizer_client.post(edit, _settings(name="Mine")).status_code == 404
    assert "Shared" not in organizer_client.get(_url("templates", tournament)).content.decode()

    organizer_client.force_login(host)
    assert organizer_client.post(edit, _settings(name="Ours")).status_code == 302
    template.refresh_from_db()
    assert template.name == "Ours"


def test_interview_filters_keep_choices_comments_are_private_and_hosts_see_every_sport(
    client, organizer_client, host, tournament, league, interview, interviewer
):
    """The Assignments and Status filters keep the chosen interviews (a comma in a name is no
    separator), Templates has none; the team page shows comments to the committee only;
    reopening makes a submitted score editable again; the hub lists the interviews of every
    sport for hosts. All on one `client`: each step logs in again."""
    # Status and the Ranking page's Interviews tab read every rubric together, so one more
    # interview adds no read. This comes first: Status remembers the filter chosen below.
    ranking = reverse("soccer:ranking_interviews", kwargs={"slug": tournament.slug})
    for tab in (_url("status", tournament), ranking):
        reads = []
        for _ in range(2):
            with CaptureQueriesContext(connection) as queries:
                assert organizer_client.get(tab).status_code == 200
            tables = ('FROM "interviews_interviewblock"', 'FROM "interviews_interviewquestion"')
            reads.append([sum(table in q["sql"] for q in queries) for table in tables])
            InterviewFactory(league=league, name="One more")
        assert reads[0] == reads[1] and all(reads[0]), tab
        Interview.objects.filter(name="One more").delete()
    poster, lab = _two_interviews(league)
    comma = Interview.objects.create(league=league, name="Talk, part 2")
    Interview.objects.create(league=league, name="Talk")  # a piece of the comma name
    for tab in ("assignments", "status"):
        url = _url(tab, tournament)
        if tab == "status":  # the one-name filter and its checked box; both tabs share the rest
            page = organizer_client.get(url, {"interview": "Lab talk"}).content.decode()
            assert 'id="interviews-interview"' in page and 'value="Poster talk"' in page
            assert re.search(r'value="Lab talk"[^>]*checked', page)
            assert f'id="interview-{lab.pk}"' in page and f'id="interview-{poster.pk}"' not in page
        page = organizer_client.get(url, {"interview": ["Lab talk", "Talk, part 2"]})
        shown = set(re.findall(r'id="interview-(\d+)"', page.content.decode()))
        assert shown == {str(lab.pk), str(comma.pk)}, tab  # not "Talk"
    page = organizer_client.get(_url("templates", tournament)).content.decode()
    assert 'id="interviews-interview"' not in page

    team = TeamFactory(league=interview.league)
    block = interview.review_blocks.get(title="Robot")
    score_by_title(
        interview,
        team,
        interviewer,
        {"Design": 5},
        comments={str(block.pk): "Neat wiring", "overall": "Great team"},
    )
    url = _url("team", tournament, pk=interview.pk, team_pk=team.pk)
    page = organizer_client.get(url).content.decode()
    assert "Neat wiring" in page and "Great team" in page
    organizer_client.post(
        _url("score_reopen", tournament, pk=interview.pk, team_pk=team.pk),
        {"interviewer": interviewer.pk},
    )
    assert InterviewScore.objects.get(team=team).submitted_at is None
    assert "In progress" in organizer_client.get(url).content.decode()

    client.force_login(interviewer)
    assert client.get(url).status_code == 403
    rescue = staff_client(client, tournament, "rescue.committee")
    LeagueFactory(tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue")
    assert rescue.get(url).status_code == 404

    client.force_login(host)
    hub = _url("hub", tournament)
    body = client.get(hub).content.decode()
    assert "Infrared" in body and "Rescue Line" in body


def _two_interviews(league):
    return [Interview.objects.create(league=league, name=n) for n in ("Poster talk", "Lab talk")]


def test_assignments_follow_the_interviewers_roles_and_the_archive_hides_the_forms(
    organizer_client, tournament, interview
):
    """Assign gives each team its number of interviewers; a declined or unlinked interviewer, or
    one who loses the role, loses their assignments (a committee member may still be assigned by
    hand, a score stays stored); an archived tournament shows no add buttons or forms."""
    from django.utils import timezone

    from core.models import Person
    from core.people.service import set_account, set_status
    from tests.helpers import give_permission, permission_assignments

    teams = [TeamFactory(league=interview.league) for _ in range(3)]
    for _ in range(3):
        interviewer_user(tournament)
    organizer_client.post(
        _url("assignments", tournament), {"action": "assign", "interview": interview.pk}
    )
    for team in teams:
        assert InterviewAssignment.objects.filter(interview=interview, team=team).count() == 2
    InterviewAssignment.objects.all().delete()

    team = teams[0]
    kept, declined, unlinked, lapsed, committee = (interviewer_user(tournament) for _ in range(5))
    give_permission(committee, tournament, "soccer.committee")  # may still be assigned by hand
    for user in (kept, declined, unlinked, lapsed, committee):
        score_by_title(interview, team, user, {})
    set_status(Person.objects.get(user=declined), Person.Status.DECLINED, by=None)
    set_account(Person.objects.get(user=unlinked), None)
    for user in (lapsed, committee):
        permission_assignments(tournament, user, "soccer.interviewer").delete()
    assert set(InterviewAssignment.objects.values_list("interviewer", flat=True)) == {
        kept.pk,
        committee.pk,
    }
    assert InterviewScore.objects.filter(interviewer=lapsed).exists()  # the score stays stored

    tournament.is_archived, tournament.archived_at = True, timezone.now()
    tournament.save()
    pages = "".join(
        organizer_client.get(_url(name, tournament)).content.decode()
        for name in ("hub", "templates", "assignments")
    )
    assert "Add interview" not in pages and "New template" not in pages
    assert "Add by hand" not in pages
    # Sign-out and the language menu only.
    everywhere = pages.count('action="/accounts/logout/"') + pages.count("data-language-form")
    assert pages.count('method="post"') == everywhere
