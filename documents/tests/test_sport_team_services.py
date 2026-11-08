"""A sport committee manages the Cabinet and surveys of its own sport only; hosts see all.

The committee tests run once per sport (``side``): its folders, surveys and portal bypass,
and the refusal of the other sport's."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import League, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    add_member,
    add_staff,
    make_rescue_league,
)
from documents.models import CabinetFile, Survey
from documents.tests.factories import (
    INPUT_QUESTION,
    REQUIRED_TEXT_QUESTION,
    CabinetFileFactory,
    SurveyAnswerFactory,
    SurveyFactory,
    SurveyFileAnswerFactory,
    setup_document,
    setup_survey,
    team_document_url,
    team_survey_url,
)

pytestmark = pytest.mark.django_db

_BUILDER_BASE = {
    "name": "Builder",
    "opens_at": "2026-01-01T00:00",
    "deadline": "2026-02-01T00:00",
    "questions_json": "[]",
}


@pytest.fixture
def world():
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, abbrev="SC", league_type=League.Type.SOCCER)
    return {
        "tournament": tournament,
        "rescue": rescue,
        "soccer": soccer,
        "rescue_team": TeamFactory(league=rescue, name="RescueTeam"),
        "soccer_team": TeamFactory(league=soccer, name="SoccerTeam"),
    }


@pytest.fixture(params=["rescue", "soccer"])
def side(request, world):
    """The sport under test and the other one."""
    sport = request.param
    other = "soccer" if sport == "rescue" else "rescue"
    return SimpleNamespace(
        sport=sport,
        other_sport=other,
        committee=add_staff(world["tournament"], f"{sport}.committee"),
        league=world[sport],
        team=world[f"{sport}_team"],
        other_league=world[other],
        other_team=world[f"{other}_team"],
    )


def _kw(world, **extra):
    return {"slug": world["tournament"].slug, **extra}


def _host(world):
    return add_member(world["tournament"], TournamentMembership.Role.HOST)


def _survey_url(name, world, survey):
    return reverse(name, kwargs=_kw(world, pk=survey.pk))


@pytest.mark.parametrize("name", ["cabinet:browse", "surveys:list"])
def test_roles_without_team_services_are_refused(client, world, name):
    client.force_login(add_staff(world["tournament"], "rescue.judge"))
    assert client.get(reverse(name, kwargs=_kw(world))).status_code == 403


# ---------------------------------------------------------------------------
# Cabinet
# ---------------------------------------------------------------------------


def test_committee_browses_only_its_sports_folders(client, world, side):
    client.force_login(side.committee)
    browse = reverse("cabinet:browse", kwargs=_kw(world))

    page = client.get(browse)

    assert page.status_code == 200
    html = page.content.decode()
    assert side.team.name in html
    assert side.other_team.name not in html
    assert {lg.abbrev for lg in page.context_data["leagues"]} == {side.league.abbrev}
    assert reverse("cabinet:league", kwargs=_kw(world, abbrev=side.league.abbrev)) in html
    other_league = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.other_league.abbrev))
    assert other_league not in html
    filtered = client.get(f"{browse}?sport={side.sport}").content.decode()
    assert side.team.name in filtered and side.other_team.name not in filtered


def test_a_committee_sees_only_its_sports_wider_folder(client, world, side):
    client.force_login(side.committee)
    page = client.get(
        reverse("cabinet:browse", kwargs=_kw(world)) + f"?sport={side.sport}"
    ).content.decode()
    assert f"All {side.sport.title()} teams" in page and "Everyone" not in page


def test_a_sport_folder_is_for_that_sports_committee(client, world, side):
    client.force_login(side.committee)
    own = reverse("cabinet:sport", kwargs=_kw(world, sport=side.sport))
    other = reverse("cabinet:sport", kwargs=_kw(world, sport=side.other_sport))
    assert client.get(own).status_code == 200
    assert client.get(other).status_code == 403
    assert (
        client.get(reverse("cabinet:sport", kwargs=_kw(world, sport="nonsense"))).status_code == 404
    )


def test_host_browses_every_cabinet_folder(client, world):
    client.force_login(_host(world))
    browse = reverse("cabinet:browse", kwargs=_kw(world))

    everything = client.get(browse).content.decode()
    assert "RescueTeam" in everything and "SoccerTeam" in everything  # no sport: every league
    rescue = client.get(browse + "?sport=rescue").content.decode()
    soccer = client.get(browse + "?sport=soccer").content.decode()

    assert "RescueTeam" in rescue
    assert "SoccerTeam" not in rescue  # each sport's page lists its own teams (N125)
    assert "SoccerTeam" in soccer and "RescueTeam" not in soccer
    assert "Everyone" in everything and not any("Everyone" in page for page in (rescue, soccer))


def test_committee_uses_its_sports_folders(client, world, side, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    client.force_login(side.committee)
    url = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.league.abbrev))
    assert client.get(url).status_code == 200

    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(url, {"file": upload}).status_code == 302
    cabinet_file = CabinetFile.objects.get(league=side.league)
    serve = reverse("cabinet:file", kwargs=_kw(world, file_pk=cabinet_file.pk))
    served = client.get(serve)
    assert served.status_code == 200
    assert b"".join(served.streaming_content) == b"hello"
    assert client.post(url, {"delete": cabinet_file.pk}).status_code == 302
    assert not CabinetFile.objects.filter(tournament=tournament).exists()


def test_committee_cannot_open_the_other_sports_cabinet_folders(
    client, world, side, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    team_file = CabinetFileFactory(tournament=tournament, team=side.other_team)
    league_file = CabinetFileFactory(tournament=tournament, league=side.other_league)
    client.force_login(side.committee)
    team_url = reverse("cabinet:team", kwargs=_kw(world, team_pk=side.other_team.pk))
    league_url = reverse("cabinet:league", kwargs=_kw(world, abbrev=side.other_league.abbrev))

    assert client.get(team_url).status_code == 403
    assert client.get(league_url).status_code == 403
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(team_url, {"file": upload}).status_code == 403
    assert client.post(team_url, {"delete": team_file.pk}).status_code == 403
    for cabinet_file in (team_file, league_file):
        serve = reverse("cabinet:file", kwargs=_kw(world, file_pk=cabinet_file.pk))
        assert client.get(serve).status_code == 403
    assert CabinetFile.objects.filter(pk=team_file.pk).exists()


def test_host_opens_soccer_cabinet_folder(client, world):
    client.force_login(_host(world))
    url = reverse("cabinet:team", kwargs=_kw(world, team_pk=world["soccer_team"].pk))
    assert client.get(url).status_code == 200


# ---------------------------------------------------------------------------
# Surveys
# ---------------------------------------------------------------------------


def test_committee_lists_only_its_sports_surveys(client, world, side):
    tournament = world["tournament"]
    mine = SurveyFactory(tournament=tournament, name="Mine", leagues=[side.league])
    SurveyFactory(tournament=tournament, name="Everybody")
    SurveyFactory(tournament=tournament, name="Other", leagues=[side.other_league])
    SurveyFactory(
        tournament=tournament, name="Mixed", teams=[side.other_team], leagues=[side.league]
    )
    client.force_login(side.committee)

    resp = client.get(reverse("surveys:list", kwargs=_kw(world)))

    assert resp.status_code == 200
    assert list(resp.context["surveys"]) == [mine]
    assert client.get(_survey_url("surveys:edit", world, mine)).status_code == 200


def test_host_lists_every_survey(client, world):
    SurveyFactory(tournament=world["tournament"], name="Everybody")
    SurveyFactory(tournament=world["tournament"], name="Soccer", leagues=[world["soccer"]])
    client.force_login(_host(world))

    resp = client.get(reverse("surveys:list", kwargs=_kw(world)))

    assert len(resp.context["surveys"]) == 2


def test_committee_cannot_open_untargeted_or_other_sports_surveys(client, world, side):
    everybody = SurveyFactory(tournament=world["tournament"])
    other = SurveyFactory(tournament=world["tournament"], teams=[side.other_team])
    client.force_login(side.committee)

    for survey in (everybody, other):
        for name in ("surveys:edit", "surveys:answers"):
            assert client.get(_survey_url(name, world, survey)).status_code == 403
        assert (
            client.post(_survey_url("surveys:edit", world, survey), _BUILDER_BASE).status_code
            == 403
        )
        assert (
            client.post(
                _survey_url("surveys:answers", world, survey),
                {"delete_team_pk": side.other_team.pk},
            ).status_code
            == 403
        )


def test_committee_cannot_reach_answers_of_teams_no_longer_targeted(
    client, world, side, settings, tmp_path
):
    """An untargeted survey later narrowed to the sport keeps the other sport's answers."""
    settings.MEDIA_ROOT = tmp_path
    survey = SurveyFactory(tournament=world["tournament"], leagues=[side.league])
    answer = SurveyAnswerFactory(survey=survey, team=side.other_team)
    file_answer = SurveyFileAnswerFactory(answer=answer)
    client.force_login(side.committee)

    file_url = reverse(
        "surveys:answer_file", kwargs=_kw(world, pk=survey.pk, file_pk=file_answer.pk)
    )
    assert client.get(file_url).status_code == 404
    client.post(
        _survey_url("surveys:answers", world, survey), {"delete_team_pk": side.other_team.pk}
    )
    assert survey.answers.filter(pk=answer.pk).exists()


def test_committee_edits_its_survey_and_must_keep_a_target(client, world, side):
    survey = SurveyFactory(tournament=world["tournament"], leagues=[side.league])
    client.force_login(side.committee)
    url = _survey_url("surveys:edit", world, survey)
    assert client.get(url).status_code == 200
    assert client.get(_survey_url("surveys:answers", world, survey)).status_code == 200

    untargeted = client.post(url, _BUILDER_BASE)
    assert untargeted.status_code == 400
    assert "leagues" in untargeted.context["form"].errors
    assert list(survey.leagues.all()) == [side.league]

    saved = client.post(url, {**_BUILDER_BASE, "teams": [str(side.team.pk)]})
    assert saved.status_code == 302


def test_builder_choices_never_offer_the_other_sport(client, world, side):
    survey = SurveyFactory(tournament=world["tournament"], leagues=[side.league])
    url = _survey_url("surveys:edit", world, survey)
    client.force_login(side.committee)

    form = client.get(url).context["form"]

    assert list(form.fields["leagues"].queryset) == [side.league]
    assert list(form.fields["teams"].queryset) == [side.team]
    # Posting the other sport's league is refused, nothing changes.
    data = {**_BUILDER_BASE, "leagues": [side.other_league.pk]}
    assert client.post(url, data).status_code == 400
    assert list(survey.leagues.all()) == [side.league]
    # A host sees every league.
    client.force_login(_host(world))
    form = client.get(url).context["form"]
    assert set(form.fields["leagues"].queryset) == {side.league, side.other_league}


def test_host_edits_untargeted_survey(client, world):
    survey = SurveyFactory(tournament=world["tournament"])
    client.force_login(_host(world))
    url = _survey_url("surveys:edit", world, survey)
    assert client.get(url).status_code == 200
    assert client.post(url, _BUILDER_BASE).status_code == 302


def test_committee_created_survey_starts_on_its_sports_leagues(client, world, side):
    client.force_login(side.committee)

    resp = client.post(reverse("surveys:list", kwargs=_kw(world)), {"name": "Fresh"})

    survey = Survey.objects.get(name="Fresh")
    assert resp.status_code == 302
    assert list(survey.leagues.all()) == [side.league]
    assert client.get(resp.url).status_code == 200


def test_host_created_survey_stays_untargeted(client, world):
    client.force_login(_host(world))
    client.post(reverse("surveys:list", kwargs=_kw(world)), {"name": "Fresh"})
    assert not Survey.objects.get(name="Fresh").leagues.exists()


@pytest.mark.parametrize("sport", ["rescue", "soccer"])
def test_committee_cannot_create_a_survey_without_its_sports_leagues(client, sport):
    tournament = TournamentFactory(is_public=False)
    client.force_login(add_staff(tournament, f"{sport}.committee"))

    resp = client.post(reverse("surveys:list", kwargs={"slug": tournament.slug}), {"name": "Fresh"})

    assert resp.status_code == 400
    assert not Survey.objects.exists()


# ---------------------------------------------------------------------------
# Team portal previews and links
# ---------------------------------------------------------------------------


def _portal_survey(world, team, survey):
    return reverse(
        "portal:survey",
        kwargs=_kw(world, team_pk=team.pk, token=team.portal.access_token, survey_pk=survey.pk),
    )


def test_teams_answer_a_survey_from_the_portal(client, world, side):
    survey = SurveyFactory(
        tournament=world["tournament"],
        leagues=[side.league],
        questions=[
            {"question_id": "q_text", "type": "input", "title": "Community work", "required": True}
        ],
    )
    url = _portal_survey(world, side.team, survey)
    assert b'name="q_text"' in client.get(url).content
    assert client.post(url, {"q_text": "We ran a robot day"}).status_code == 302
    client.force_login(side.committee)
    answers = client.get(_survey_url("surveys:answers", world, survey))
    assert b"We ran a robot day" in answers.content


def test_committee_staff_bypass_applies_on_the_portal(client, world, side):
    survey = SurveyFactory(
        tournament=world["tournament"],
        leagues=[side.league],
        opens_at=timezone.now() - timedelta(days=3),
        deadline=timezone.now() - timedelta(days=1),
        questions=[{"question_id": "q_text", "type": "input", "title": "Q", "required": True}],
    )
    url = _portal_survey(world, side.team, survey)
    assert b'name="q_text"' not in client.get(url).content
    client.force_login(side.committee)
    assert b'name="q_text"' in client.get(url).content


PREVIEW_ROLES = [
    ("rescue.committee", True),
    ("rescue.judge", False),
    ("soccer.committee", False),
]


@pytest.mark.parametrize(("role", "allowed"), PREVIEW_ROLES)
def test_survey_portal_deadline_bypass_follows_the_capability(client, role, allowed):
    tournament, _league, team, survey, profile = setup_survey(
        INPUT_QUESTION,
        survey_kwargs={
            "opens_at": timezone.now() - timedelta(days=2),
            "deadline": timezone.now() - timedelta(days=1),
        },
    )
    client.force_login(add_staff(tournament, role))

    resp = client.get(team_survey_url(tournament, team, profile.access_token, survey))

    assert (b'name="q_text"' in resp.content) is allowed


@pytest.mark.parametrize(("role", "allowed"), PREVIEW_ROLES)
def test_document_portal_deadline_bypass_follows_the_capability(client, role, allowed):
    tournament, team, profile = setup_document(
        REQUIRED_TEXT_QUESTION,
        document_kwargs={"deadline": timezone.now() - timedelta(days=1)},
    )
    client.force_login(add_staff(tournament, role))

    resp = client.get(team_document_url(tournament, team, profile.access_token))

    assert (b'name="q_text"' in resp.content) is allowed


def test_the_sidebar_offers_the_committee_its_sports_tools(client, world, side):
    client.force_login(side.committee)
    html = client.get(reverse(f"{side.sport}:landing", kwargs=_kw(world))).content.decode()
    assert reverse("cabinet:browse", kwargs=_kw(world)) in html
    assert reverse("surveys:list", kwargs=_kw(world)) in html


def test_landing_and_league_pages_link_the_three_areas_for_the_committee_only(client, world):
    landing = reverse("rescue:landing", kwargs=_kw(world))
    league = reverse("rescue:league", kwargs=_kw(world, abbrev=world["rescue"].abbrev))
    links = [
        reverse("cabinet:browse", kwargs=_kw(world)),
        reverse("surveys:list", kwargs=_kw(world)),
    ]

    client.force_login(add_staff(world["tournament"], "rescue.committee"))
    assert links[1] in client.get(league).content.decode()

    client.force_login(add_staff(world["tournament"], "rescue.judge"))
    html = client.get(landing).content.decode()
    assert not any(link in html for link in links)

    # The soccer committee gets the Cabinet and surveys as soccer tools, only.
    client.force_login(add_staff(world["tournament"], "soccer.committee"))
    html = client.get(landing).content.decode()
    assert all(link in html for link in links)
    assert reverse("rescue:rounds", kwargs=_kw(world)) not in html
    assert reverse("rescue:fields", kwargs=_kw(world)) not in html
