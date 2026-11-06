"""The rescue committee manages cabinet, reservations and surveys in rescue leagues only."""

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import League, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from rescue.models import CabinetFile, Survey
from rescue.reservations import RescueReservationBooking
from rescue.tests import test_documents as documents_tests
from rescue.tests import test_reservations as reservations_tests
from rescue.tests import test_surveys as surveys_tests
from rescue.tests.factories import (
    CabinetFileFactory,
    RescueReservationFactory,
    RescueReservationSlotFactory,
    SurveyAnswerFactory,
    SurveyFactory,
    SurveyFileAnswerFactory,
)
from rescue.tests.test_views import _member, _rescue_league, _staff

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


def _committee(world, role="rescue.committee"):
    return _staff(world["tournament"], role)


@pytest.mark.parametrize("name", ["cabinet_browse", "reservation_list", "survey_list"])
def test_roles_without_team_services_are_refused(client, world, name):
    client.force_login(_staff(world["tournament"], "rescue.judge"))
    assert client.get(reverse(f"rescue:{name}", kwargs=_kw(world))).status_code == 403


def test_soccer_committee_has_no_reservations(client, world):
    """Reservations stay Rescue's; the Cabinet and surveys are open to soccer (#402)."""
    client.force_login(_staff(world["tournament"], "soccer.committee"))
    assert client.get(reverse("rescue:reservation_list", kwargs=_kw(world))).status_code == 403


# ---------------------------------------------------------------------------
# Cabinet
# ---------------------------------------------------------------------------


def test_committee_browses_only_rescue_folders(client, world):
    client.force_login(_committee(world))

    resp = client.get(reverse("rescue:cabinet_browse", kwargs=_kw(world)))

    assert resp.status_code == 200
    html = resp.content.decode()
    assert "RescueTeam" in html
    assert "SoccerTeam" not in html
    assert reverse("rescue:cabinet_league", kwargs=_kw(world, abbrev="SC")) not in html
    assert (
        reverse("rescue:cabinet_league", kwargs=_kw(world, abbrev=world["rescue"].abbrev)) in html
    )


def test_host_browses_every_cabinet_folder(client, world):
    client.force_login(_member(world["tournament"], TournamentMembership.Role.HOST))

    html = client.get(reverse("rescue:cabinet_browse", kwargs=_kw(world))).content.decode()

    assert "RescueTeam" in html
    assert "SoccerTeam" not in html  # the Soccer page lists the soccer teams (N125)
    soccer = client.get(reverse("materials:cabinet_browse", kwargs=_kw(world))).content.decode()
    assert "SoccerTeam" in soccer and "RescueTeam" not in soccer


def test_committee_uses_rescue_folders(client, world, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    client.force_login(_committee(world))
    url = reverse("rescue:cabinet_league", kwargs=_kw(world, abbrev=world["rescue"].abbrev))
    assert client.get(url).status_code == 200

    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(url, {"file": upload}).status_code == 302
    cabinet_file = CabinetFile.objects.get(league=world["rescue"])
    serve = reverse("rescue:cabinet_file", kwargs=_kw(world, file_pk=cabinet_file.pk))
    served = client.get(serve)
    assert served.status_code == 200
    assert b"".join(served.streaming_content) == b"hello"
    assert client.post(url, {"delete": cabinet_file.pk}).status_code == 302
    assert not CabinetFile.objects.filter(tournament=tournament).exists()


def test_committee_cannot_open_soccer_cabinet_folders(client, world, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = world["tournament"]
    soccer_file = CabinetFileFactory(tournament=tournament, team=world["soccer_team"])
    league_file = CabinetFileFactory(tournament=tournament, league=world["soccer"])
    client.force_login(_committee(world))
    team_url = reverse("rescue:cabinet_team", kwargs=_kw(world, team_pk=world["soccer_team"].pk))
    league_url = reverse("rescue:cabinet_league", kwargs=_kw(world, abbrev="SC"))

    assert client.get(team_url).status_code == 403
    assert client.get(league_url).status_code == 403
    upload = SimpleUploadedFile("a.txt", b"hello", content_type="text/plain")
    assert client.post(team_url, {"file": upload}).status_code == 403
    assert client.post(team_url, {"delete": soccer_file.pk}).status_code == 403
    for cabinet_file in (soccer_file, league_file):
        serve = reverse("rescue:cabinet_file", kwargs=_kw(world, file_pk=cabinet_file.pk))
        assert client.get(serve).status_code == 403
    assert CabinetFile.objects.filter(pk=soccer_file.pk).exists()


def test_host_opens_soccer_cabinet_folder(client, world):
    client.force_login(_member(world["tournament"], TournamentMembership.Role.HOST))
    url = reverse("rescue:cabinet_team", kwargs=_kw(world, team_pk=world["soccer_team"].pk))
    assert client.get(url).status_code == 200


# ---------------------------------------------------------------------------
# Reservations
# ---------------------------------------------------------------------------


def test_committee_manages_reservations(client, world):
    reservation = RescueReservationFactory(
        tournament=world["tournament"], leagues=[world["rescue"]]
    )
    client.force_login(_committee(world))

    for name in ("reservation_edit", "reservation_slots", "reservation_bookings"):
        url = reverse(f"rescue:{name}", kwargs=_kw(world, pk=reservation.pk))
        assert client.get(url).status_code == 200, name
    assert client.get(reverse("rescue:reservation_list", kwargs=_kw(world))).status_code == 200
    resp = client.post(reverse("rescue:reservation_list", kwargs=_kw(world)), {"name": "New"})
    assert resp.status_code == 302


# ---------------------------------------------------------------------------
# Surveys
# ---------------------------------------------------------------------------


def _survey_url(name, world, survey):
    return reverse(f"rescue:{name}", kwargs=_kw(world, pk=survey.pk))


def test_committee_lists_only_rescue_targeted_surveys(client, world):
    mine = SurveyFactory(
        tournament=world["tournament"], name="Rescue only", leagues=[world["rescue"]]
    )
    SurveyFactory(tournament=world["tournament"], name="Everybody")
    SurveyFactory(tournament=world["tournament"], name="Soccer", leagues=[world["soccer"]])
    SurveyFactory(
        tournament=world["tournament"],
        name="Mixed",
        teams=[world["soccer_team"]],
        leagues=[world["rescue"]],
    )
    client.force_login(_committee(world))

    resp = client.get(reverse("rescue:survey_list", kwargs=_kw(world)))

    assert resp.status_code == 200
    assert list(resp.context["surveys"]) == [mine]


def test_host_lists_every_survey(client, world):
    SurveyFactory(tournament=world["tournament"], name="Everybody")
    SurveyFactory(tournament=world["tournament"], name="Soccer", leagues=[world["soccer"]])
    client.force_login(_member(world["tournament"], TournamentMembership.Role.HOST))

    resp = client.get(reverse("rescue:survey_list", kwargs=_kw(world)))

    assert len(resp.context["surveys"]) == 2


def test_committee_cannot_open_untargeted_or_soccer_surveys(client, world):
    everybody = SurveyFactory(tournament=world["tournament"])
    soccer = SurveyFactory(tournament=world["tournament"], teams=[world["soccer_team"]])
    client.force_login(_committee(world))

    for survey in (everybody, soccer):
        for name in ("survey_edit", "survey_answers"):
            assert client.get(_survey_url(name, world, survey)).status_code == 403
        assert (
            client.post(_survey_url("survey_edit", world, survey), _BUILDER_BASE).status_code == 403
        )
        assert (
            client.post(
                _survey_url("survey_answers", world, survey),
                {"delete_team_pk": world["soccer_team"].pk},
            ).status_code
            == 403
        )


def test_committee_cannot_reach_answers_of_teams_no_longer_targeted(
    client, world, settings, tmp_path
):
    """An untargeted survey later narrowed to rescue keeps the soccer team's answers."""
    settings.MEDIA_ROOT = tmp_path
    survey = SurveyFactory(tournament=world["tournament"], leagues=[world["rescue"]])
    answer = SurveyAnswerFactory(survey=survey, team=world["soccer_team"])
    file_answer = SurveyFileAnswerFactory(answer=answer)
    client.force_login(_committee(world))

    file_url = reverse(
        "rescue:survey_answer_file", kwargs=_kw(world, pk=survey.pk, file_pk=file_answer.pk)
    )
    assert client.get(file_url).status_code == 404
    client.post(
        _survey_url("survey_answers", world, survey), {"delete_team_pk": world["soccer_team"].pk}
    )
    assert survey.answers.filter(pk=answer.pk).exists()


def test_committee_edits_rescue_survey_and_must_keep_a_target(client, world):
    survey = SurveyFactory(tournament=world["tournament"], leagues=[world["rescue"]])
    client.force_login(_committee(world))
    url = _survey_url("survey_edit", world, survey)
    assert client.get(url).status_code == 200
    assert client.get(_survey_url("survey_answers", world, survey)).status_code == 200

    untargeted = client.post(url, _BUILDER_BASE)
    assert untargeted.status_code == 400
    assert "leagues" in untargeted.context["form"].errors
    assert list(survey.leagues.all()) == [world["rescue"]]

    saved = client.post(url, {**_BUILDER_BASE, "teams": [str(world["rescue_team"].pk)]})
    assert saved.status_code == 302


def test_builder_choices_never_offer_soccer(client, world):
    survey = SurveyFactory(tournament=world["tournament"], leagues=[world["rescue"]])
    client.force_login(_committee(world))

    form = client.get(_survey_url("survey_edit", world, survey)).context["form"]

    assert list(form.fields["leagues"].queryset) == [world["rescue"]]
    assert list(form.fields["teams"].queryset) == [world["rescue_team"]]


def test_host_edits_untargeted_survey(client, world):
    survey = SurveyFactory(tournament=world["tournament"])
    client.force_login(_member(world["tournament"], TournamentMembership.Role.HOST))
    url = _survey_url("survey_edit", world, survey)
    assert client.get(url).status_code == 200
    assert client.post(url, _BUILDER_BASE).status_code == 302


def test_committee_created_survey_starts_on_rescue_leagues(client, world):
    client.force_login(_committee(world))

    resp = client.post(reverse("rescue:survey_list", kwargs=_kw(world)), {"name": "Fresh"})

    survey = Survey.objects.get(name="Fresh")
    assert resp.status_code == 302
    assert list(survey.leagues.all()) == [world["rescue"]]
    assert client.get(resp.url).status_code == 200


def test_host_created_survey_stays_untargeted(client, world):
    client.force_login(_member(world["tournament"], TournamentMembership.Role.HOST))
    client.post(reverse("rescue:survey_list", kwargs=_kw(world)), {"name": "Fresh"})
    assert not Survey.objects.get(name="Fresh").leagues.exists()


def test_committee_cannot_create_a_survey_without_rescue_leagues(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.post(
        reverse("rescue:survey_list", kwargs={"slug": tournament.slug}), {"name": "Fresh"}
    )

    assert resp.status_code == 400
    assert not Survey.objects.exists()


# ---------------------------------------------------------------------------
# Team portal previews and links
# ---------------------------------------------------------------------------


PREVIEW_ROLES = [
    ("rescue.committee", True),
    ("rescue.judge", False),
    ("soccer.committee", False),
]


@pytest.mark.parametrize(("role", "allowed"), PREVIEW_ROLES)
def test_reservation_portal_deadline_bypass_follows_the_capability(client, role, allowed):
    tournament, _league, team, reservation, profile = reservations_tests._setup(
        reservation_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )
    slot = RescueReservationSlotFactory(reservation=reservation, capacity=1)
    client.force_login(_staff(tournament, role))

    resp = client.post(
        reservations_tests._team_reservation_url(
            tournament, team, profile.access_token, reservation
        ),
        {"slot_pk": slot.pk},
    )

    assert (resp.status_code == 302) is allowed
    assert RescueReservationBooking.objects.filter(slot=slot, team=team).exists() is allowed


@pytest.mark.parametrize(("role", "allowed"), PREVIEW_ROLES)
def test_survey_portal_deadline_bypass_follows_the_capability(client, role, allowed):
    tournament, _league, team, survey, profile = surveys_tests._setup(
        surveys_tests.INPUT_QUESTION,
        survey_kwargs={
            "opens_at": timezone.now() - timedelta(days=2),
            "deadline": timezone.now() - timedelta(days=1),
        },
    )
    client.force_login(_staff(tournament, role))

    resp = client.get(
        surveys_tests._team_survey_url(tournament, team, profile.access_token, survey)
    )

    assert (b'name="q_text"' in resp.content) is allowed


@pytest.mark.parametrize(("role", "allowed"), PREVIEW_ROLES)
def test_document_portal_deadline_bypass_follows_the_capability(client, role, allowed):
    tournament, team, profile = documents_tests._setup(
        documents_tests.REQUIRED_TEXT_QUESTION,
        document_kwargs={"deadline": timezone.now() - timedelta(days=1)},
    )
    client.force_login(_staff(tournament, role))

    resp = client.get(documents_tests._team_document_url(tournament, team, profile.access_token))

    assert (b'name="q_text"' in resp.content) is allowed


def test_landing_and_league_pages_link_the_three_areas_for_the_committee_only(client, world):
    landing = reverse("rescue:landing", kwargs=_kw(world))
    league = reverse("rescue:league", kwargs=_kw(world, abbrev=world["rescue"].abbrev))
    links = [
        reverse("rescue:cabinet_browse", kwargs=_kw(world)),
        reverse("rescue:reservation_list", kwargs=_kw(world)),
        reverse("rescue:survey_list", kwargs=_kw(world)),
    ]

    client.force_login(_committee(world))
    html = client.get(landing).content.decode()
    assert all(link in html for link in links)
    assert links[2] in client.get(league).content.decode()

    client.force_login(_staff(world["tournament"], "rescue.judge"))
    html = client.get(landing).content.decode()
    assert not any(link in html for link in links)

    # The soccer committee gets the Cabinet and surveys as soccer tools, not reservations.
    client.force_login(_staff(world["tournament"], "soccer.committee"))
    html = client.get(landing).content.decode()
    assert reverse("materials:cabinet_browse", kwargs=_kw(world)) in html and links[2] in html
    assert links[1] not in html

    client.force_login(_staff(world["tournament"], "soccer.committee"))
    html = client.get(landing).content.decode()
    assert reverse("rescue:rounds", kwargs=_kw(world)) not in html
    assert reverse("rescue:fields", kwargs=_kw(world)) not in html
