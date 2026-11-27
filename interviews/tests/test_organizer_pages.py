"""What organizers do on the Interviews page: add and edit a league's interview, assign
interviewers, read a team's scores and comments, and reopen a submitted score."""

import html
import json
import re
from urllib.parse import urlencode

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.tests.factories import staff_client
from interviews.models import Interview, InterviewAssignment, InterviewScore
from interviews.tests.factories import InterviewTemplateFactory, interviewer_user, score_by_title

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


def test_organizer_adds_an_interview_from_a_template_and_edits_it(
    organizer_client, tournament, league
):
    InterviewTemplateFactory(tournament=tournament, name="Lab talk")
    template = InterviewTemplateFactory(tournament=tournament, name="Poster talk")
    hub = organizer_client.get(_url("hub", tournament)).content.decode()
    assert f'<option value="{template.pk}">From template: Poster talk</option>' in hub

    add = _add_url(tournament, league=league.pk, template=template.pk)
    page = organizer_client.get(add).content.decode()
    assert 'value="Poster talk"' in page and not Interview.objects.exists()  # not saved yet

    organizer_client.post(add, _settings(name="Poster talk"))

    interview = Interview.objects.get(league=league)
    assert (interview.name, interview.template) == ("Poster talk", template)
    assert [b.title for b in interview.review_blocks.all()] == ["Robot", "Team"]
    assert "Poster talk" in organizer_client.get(_url("hub", tournament)).content.decode()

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
    response = organizer_client.post(
        _url("interview_edit", tournament, pk=interview.pk),
        _settings(interviewers_per_team="3", mix_leagues="on", rubric_json=json.dumps(rubric)),
    )

    assert response.status_code == 302
    interview.refresh_from_db()
    assert (interview.interviewers_per_team, interview.mix_leagues) == (3, True)
    assert [b.title for b in interview.review_blocks.all()] == ["Talk"]
    assert "Max 5 points" in organizer_client.get(_url("hub", tournament)).content.decode()


def test_only_hosts_edit_a_template_for_everyone(organizer_client, host, tournament):
    template = InterviewTemplateFactory(tournament=tournament, name="Shared", audience="")
    edit = _url("template_edit", tournament, pk=template.pk)

    assert organizer_client.post(edit, _settings(name="Mine")).status_code == 404
    assert "Shared" not in organizer_client.get(_url("templates", tournament)).content.decode()

    organizer_client.force_login(host)
    assert organizer_client.post(edit, _settings(name="Ours")).status_code == 302
    template.refresh_from_db()
    assert template.name == "Ours"


def test_hosts_open_interviews_of_every_sport_from_the_sidebar(host_client, tournament, league):
    LeagueFactory(tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue")
    hub = _url("hub", tournament)
    dashboard = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))

    assert re.search(
        rf'href="{hub}">\s*<span class="icon">✎</span><span>Interviews</span>',
        dashboard.content.decode(),
    )
    body = host_client.get(hub).content.decode()
    assert "Infrared" in body and "Rescue Line" in body


def test_invalid_settings_are_rejected_with_a_message(organizer_client, tournament, interview):
    response = organizer_client.post(
        _url("interview_edit", tournament, pk=interview.pk), _settings(teams_per_interview="5")
    )

    assert response.status_code == 400
    assert "less than or equal to 4" in response.content.decode()
    interview.refresh_from_db()
    assert interview.teams_per_interview == 1


def test_assign_gives_each_team_its_number_of_interviewers(organizer_client, tournament, interview):
    teams = [TeamFactory(league=interview.league) for _ in range(3)]
    for _ in range(3):
        interviewer_user(tournament)

    organizer_client.post(
        _url("assignments", tournament), {"action": "assign", "interview": interview.pk}
    )

    for team in teams:
        assert InterviewAssignment.objects.filter(interview=interview, team=team).count() == 2


def test_the_team_page_shows_comments_to_the_committee_only(
    client, organizer_client, tournament, interview, interviewer
):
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

    client.force_login(interviewer)
    assert client.get(url).status_code == 403
    rescue = staff_client(client, tournament, "rescue.committee")
    LeagueFactory(tournament=tournament, league_type="rescue")
    assert rescue.get(url).status_code == 404


def test_reopen_makes_a_submitted_score_editable_again(
    organizer_client, tournament, interview, interviewer
):
    team = TeamFactory(league=interview.league)
    score_by_title(interview, team, interviewer, {"Design": 5})

    organizer_client.post(
        _url("score_reopen", tournament, pk=interview.pk, team_pk=team.pk),
        {"interviewer": interviewer.pk},
    )

    assert InterviewScore.objects.get(team=team).submitted_at is None
    page = organizer_client.get(_url("team", tournament, pk=interview.pk, team_pk=team.pk))
    assert "In progress" in page.content.decode()


def _add_url(tournament, **query):
    return f"{_url('interview_add', tournament)}?{urlencode(query)}"


def test_add_interview_opens_an_unsaved_form_and_cancel_leaves_nothing(
    organizer_client, tournament, league
):
    hub = organizer_client.get(_url("hub", tournament)).content.decode()
    assert '<option value="">An empty interview</option>' in hub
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

    interview = Interview.objects.get(league=league)
    assert (interview.name, interview.review_blocks.count()) == ("Lab", 0)
    assert response.url.endswith(f"#league-{league.pk}")

    taken = organizer_client.get(_add_url(tournament, league=league.pk, name="lab"))
    assert "already has an interview called lab" in organizer_client.get(taken.url).content.decode()
    refused = organizer_client.post(add, _settings(name="lab"))
    assert refused.status_code == 400 and Interview.objects.count() == 1


def test_add_interview_from_a_template_is_named_after_it_and_made_free(
    organizer_client, tournament, league
):
    template = InterviewTemplateFactory(tournament=tournament, name="Poster talk")
    add = _add_url(tournament, league=league.pk, template=template.pk)
    organizer_client.post(add, _settings(name="Poster talk"))

    assert 'value="Poster talk (2)"' in organizer_client.get(add).content.decode()


def test_declining_or_unlinking_an_interviewer_drops_their_assignments(tournament, interview):
    from core.models import Person
    from core.people.service import set_account, set_status

    team = TeamFactory(league=interview.league)
    kept = interviewer_user(tournament)
    declined, unlinked = interviewer_user(tournament), interviewer_user(tournament)
    for user in (kept, declined, unlinked):
        InterviewAssignment.objects.create(interview=interview, team=team, interviewer=user)

    set_status(Person.objects.get(user=declined), Person.Status.DECLINED, by=None)
    set_account(Person.objects.get(user=unlinked), None)

    assert list(InterviewAssignment.objects.values_list("interviewer", flat=True)) == [kept.pk]


def test_a_template_deleted_before_save_gives_a_form_error_and_keeps_the_input(
    organizer_client, tournament, league
):
    template = InterviewTemplateFactory(tournament=tournament, name="Poster talk")
    add = _add_url(tournament, league=league.pk, template=template.pk)
    template.delete()

    response = organizer_client.post(add, _settings(name="Poster talk", description="Typed"))
    page = response.content.decode()

    assert response.status_code == 400 and not Interview.objects.exists()
    assert "The template was deleted; choose another or start empty." in page
    assert 'value="Poster talk"' in page and "Typed" in page
    action = html.unescape(re.search(r'id="document-config-form" action="([^"]*)"', page).group(1))
    organizer_client.post(action, _settings(name="Poster talk"))  # Save again: starts empty
    assert Interview.objects.get(league=league).template is None


def test_an_archived_tournament_shows_no_add_buttons_or_forms(
    organizer_client, tournament, interview
):
    TeamFactory(league=interview.league)
    from django.utils import timezone

    tournament.is_archived, tournament.archived_at = True, timezone.now()
    tournament.save()

    pages = "".join(
        organizer_client.get(_url(name, tournament)).content.decode()
        for name in ("hub", "templates", "assignments")
    )

    assert "Add interview" not in pages and "New template" not in pages
    assert "Add by hand" not in pages
    assert pages.count('method="post"') == pages.count(
        'action="/accounts/logout/"'
    )  # sign-out only


def _two_interviews(league):
    return [Interview.objects.create(league=league, name=n) for n in ("Poster talk", "Lab talk")]


@pytest.mark.parametrize("tab", ["assignments", "status"])
def test_interview_filter_keeps_the_chosen_interviews(organizer_client, tournament, league, tab):
    poster, lab = _two_interviews(league)
    comma = Interview.objects.create(league=league, name="Talk, part 2")
    Interview.objects.create(league=league, name="Talk")  # a piece of the comma name
    url = _url(tab, tournament)

    page = organizer_client.get(url, {"interview": "Lab talk"}).content.decode()

    assert 'id="interviews-interview"' in page and 'value="Poster talk"' in page
    assert re.search(r'value="Lab talk"[^>]*checked', page)
    assert f'id="interview-{lab.pk}"' in page and f'id="interview-{poster.pk}"' not in page

    page = organizer_client.get(url, {"interview": ["Lab talk", "Talk, part 2"]}).content.decode()

    shown = set(re.findall(r'id="interview-(\d+)"', page))
    assert shown == {str(lab.pk), str(comma.pk)}  # not "Talk"


def test_templates_tab_has_no_interview_filter(organizer_client, tournament, league):
    _two_interviews(league)
    page = organizer_client.get(_url("templates", tournament)).content.decode()
    assert 'id="interviews-interview"' not in page


def test_interviewers_tab_order_and_pick_list_popovers(organizer_client, tournament, interview):
    interviewer_user(tournament)
    TeamFactory(league=interview.league)
    page = organizer_client.get(_url("assignments", tournament)).content.decode()
    nav = page[page.index("Interviews</a>") :]
    labels = ["Interviews</a>", "Status</a>", "Interviewers</a>", "Schedule</a>", "Templates</a>"]
    positions = [nav.index(label) for label in labels]
    assert positions == sorted(positions)
    assert "data-pl-popover" in page and "data-pl-no-submit" in page
    assert "Select all interviewers" in page and "Select all teams" in page


def test_an_interviewer_who_loses_the_role_loses_their_assignments(tournament, interview):
    from tests.helpers import give_permission, permission_assignments

    team = TeamFactory(league=interview.league)
    kept, lapsed, committee = (interviewer_user(tournament) for _ in range(3))
    give_permission(committee, tournament, "soccer.committee")  # may still be assigned by hand
    for user in (kept, lapsed, committee):
        score_by_title(interview, team, user, {})

    for user in (lapsed, committee):
        permission_assignments(tournament, user, "soccer.interviewer").delete()

    assert set(InterviewAssignment.objects.values_list("interviewer", flat=True)) == {
        kept.pk,
        committee.pk,
    }
    assert InterviewScore.objects.filter(interviewer=lapsed).exists()  # the score stays stored
