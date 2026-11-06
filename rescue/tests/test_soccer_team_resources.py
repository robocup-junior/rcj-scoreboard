"""#402 follow-up: surveys and the Cabinet for soccer leagues (hosts and the soccer committee)."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import League, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from rescue.models import CabinetFile, RescueTeamProfile, Survey
from rescue.tests.factories import CabinetFileFactory, SurveyFactory
from rescue.tests.test_views import _member, _rescue_league, _staff

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory(is_public=False)
    rescue = _rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SC", league_type=League.Type.SOCCER)
    return {
        "tournament": tournament,
        "rescue": rescue,
        "soccer": soccer,
        "rescue_team": TeamFactory(league=rescue, name="RescueTeam"),
        "soccer_team": TeamFactory(league=soccer, name="SoccerTeam"),
    }


def _kw(world, **extra):
    return {"slug": world["tournament"].slug, **extra}


def _soccer_committee(world):
    return _staff(world["tournament"], "soccer.committee")


def test_soccer_committee_browses_only_soccer_folders(client, world):
    client.force_login(_soccer_committee(world))
    html = client.get(reverse("materials:cabinet_browse", kwargs=_kw(world))).content.decode()
    assert "SoccerTeam" in html
    assert "RescueTeam" not in html
    assert reverse("rescue:cabinet_league", kwargs=_kw(world, abbrev="SC")) in html


def test_soccer_committee_uses_soccer_folders_not_rescue_ones(client, world, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    client.force_login(_soccer_committee(world))
    url = reverse("rescue:cabinet_league", kwargs=_kw(world, abbrev="SC"))
    upload = SimpleUploadedFile("rules.txt", b"all the stuff", content_type="text/plain")
    assert client.post(url, {"file": upload}).status_code == 302
    cabinet_file = CabinetFile.objects.get(league=world["soccer"])
    serve = reverse("rescue:cabinet_file", kwargs=_kw(world, file_pk=cabinet_file.pk))
    served = client.get(serve)
    assert served.status_code == 200
    assert b"".join(served.streaming_content) == b"all the stuff"
    assert client.post(url, {"delete": cabinet_file.pk}).status_code == 302
    assert not CabinetFile.objects.filter(tournament=tournament).exists()

    rescue_file = CabinetFileFactory(tournament=tournament, team=world["rescue_team"])
    other = reverse("rescue:cabinet_team", kwargs=_kw(world, team_pk=world["rescue_team"].pk))
    assert client.get(other).status_code == 403
    assert (
        client.get(
            reverse("rescue:cabinet_file", kwargs=_kw(world, file_pk=rescue_file.pk))
        ).status_code
        == 403
    )
    assert client.post(other, {"delete": rescue_file.pk}).status_code == 403
    assert CabinetFile.objects.filter(pk=rescue_file.pk).exists()


def test_rescue_committee_still_does_not_reach_soccer_folders(client, world):
    client.force_login(_staff(world["tournament"], "rescue.committee"))
    url = reverse("rescue:cabinet_team", kwargs=_kw(world, team_pk=world["soccer_team"].pk))
    assert client.get(url).status_code == 403


def test_soccer_committee_surveys_stay_in_soccer(client, world):
    mine = SurveyFactory(
        tournament=world["tournament"], name="Community", leagues=[world["soccer"]]
    )
    SurveyFactory(tournament=world["tournament"], name="Rescue", leagues=[world["rescue"]])
    SurveyFactory(tournament=world["tournament"], name="Everybody")
    client.force_login(_soccer_committee(world))
    resp = client.get(reverse("rescue:survey_list", kwargs=_kw(world)))
    assert list(resp.context["surveys"]) == [mine]
    assert (
        client.get(reverse("rescue:survey_edit", kwargs=_kw(world, pk=mine.pk))).status_code == 200
    )
    other = Survey.objects.get(name="Rescue")
    assert (
        client.get(reverse("rescue:survey_edit", kwargs=_kw(world, pk=other.pk))).status_code == 403
    )


def test_a_new_survey_of_the_soccer_committee_starts_on_soccer_leagues(client, world):
    client.force_login(_soccer_committee(world))
    resp = client.post(reverse("rescue:survey_list", kwargs=_kw(world)), {"name": "Community"})
    assert resp.status_code == 302
    survey = Survey.objects.get(name="Community")
    assert list(survey.leagues.all()) == [world["soccer"]]


def test_the_builder_only_offers_the_committees_own_leagues(client, world):
    survey = SurveyFactory(tournament=world["tournament"], leagues=[world["soccer"]])
    url = reverse("rescue:survey_edit", kwargs=_kw(world, pk=survey.pk))
    client.force_login(_soccer_committee(world))
    form = client.get(url).context["form"]
    assert list(form.fields["leagues"].queryset) == [world["soccer"]]
    assert list(form.fields["teams"].queryset) == [world["soccer_team"]]
    # Posting the rescue league is refused, nothing changes.
    data = {
        "name": "Community",
        "opens_at": "2026-01-01T00:00",
        "deadline": "2026-02-01T00:00",
        "questions_json": "[]",
        "leagues": [world["rescue"].pk],
    }
    assert client.post(url, data).status_code == 400
    assert list(survey.leagues.all()) == [world["soccer"]]
    # A host sees every league.
    client.force_login(_member(world["tournament"], TournamentMembership.Role.HOST))
    form = client.get(url).context["form"]
    assert set(form.fields["leagues"].queryset) == {world["soccer"], world["rescue"]}


def test_soccer_teams_answer_a_survey_from_the_portal(client, world):
    survey = SurveyFactory(
        tournament=world["tournament"],
        leagues=[world["soccer"]],
        questions=[
            {"question_id": "q_text", "type": "input", "title": "Community work", "required": True}
        ],
    )
    profile = RescueTeamProfile.objects.create(team=world["soccer_team"])
    url = reverse(
        "rescue:team_survey",
        kwargs=_kw(
            world, team_pk=world["soccer_team"].pk, token=profile.access_token, survey_pk=survey.pk
        ),
    )
    assert b'name="q_text"' in client.get(url).content
    assert client.post(url, {"q_text": "We ran a robot day"}).status_code == 302
    answers_url = reverse("rescue:survey_answers", kwargs=_kw(world, pk=survey.pk))
    client.force_login(_soccer_committee(world))
    assert b"We ran a robot day" in client.get(answers_url).content


def test_soccer_committee_staff_bypass_applies_on_the_portal(client, world):
    from datetime import timedelta

    from django.utils import timezone

    survey = SurveyFactory(
        tournament=world["tournament"],
        leagues=[world["soccer"]],
        opens_at=timezone.now() - timedelta(days=3),
        deadline=timezone.now() - timedelta(days=1),
        questions=[{"question_id": "q_text", "type": "input", "title": "Q", "required": True}],
    )
    profile = RescueTeamProfile.objects.create(team=world["soccer_team"])
    url = reverse(
        "rescue:team_survey",
        kwargs=_kw(
            world, team_pk=world["soccer_team"].pk, token=profile.access_token, survey_pk=survey.pk
        ),
    )
    assert b'name="q_text"' not in client.get(url).content
    client.force_login(_soccer_committee(world))
    assert b'name="q_text"' in client.get(url).content


def test_the_sidebar_offers_soccer_tools_to_the_soccer_committee(client, world):
    client.force_login(_soccer_committee(world))
    html = client.get(reverse("soccer:landing", kwargs=_kw(world))).content.decode()
    assert reverse("materials:cabinet_browse", kwargs=_kw(world)) in html
    assert reverse("rescue:survey_list", kwargs=_kw(world)) in html
    assert reverse("rescue:reservation_list", kwargs=_kw(world)) not in html
