import pytest
from django.contrib import admin
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import (
    Match,
    Referee,
    RefereeTeamConflict,
)
from soccer.tests import factories

pytestmark = pytest.mark.django_db


def _schedule_template():
    return TournamentFactory().schedule_template  # created by a post_save signal


@pytest.mark.parametrize(
    "model, factory",
    [
        ("soccerstageconfig", factories.SoccerStageConfigFactory),
        ("refereeleagueeligibility", factories.RefereeLeagueEligibilityFactory),
    ],
)
def test_admin_pages_render(admin_client, model, factory):
    obj = factory()
    for url in (
        reverse(f"admin:soccer_{model}_changelist"),
        reverse(f"admin:soccer_{model}_add"),
        reverse(f"admin:soccer_{model}_change", args=[obj.pk]),
    ):
        assert admin_client.get(url).status_code == 200, url


def test_match_confirmations_are_readonly():
    readonly = admin.site._registry[Match].get_readonly_fields(request=None, obj=None)
    assert {"home_confirmed", "away_confirmed"} <= set(readonly)


@pytest.mark.parametrize("model", ["soccerstageconfig"])
def test_change_form_post_cannot_swap_one_to_one_target(admin_client, model):
    if model == "soccerstageconfig":
        obj = factories.SoccerStageConfigFactory()
        field, original = "stage", obj.stage_id
        data = {"stage": StageFactory().pk, "rr_legs": obj.rr_legs}
    else:
        obj = _schedule_template()
        field, original = "tournament", obj.tournament_id
        data = {
            "tournament": TournamentFactory().pk,
            "default_match_duration": "00:25:00",
            "default_period_duration": "00:10:00",
            "default_half_time_duration": "00:05:00",
            "break_between_matches": "00:05:00",
            "autoplace_enabled": "on",
        }
    url = reverse(f"admin:soccer_{model}_change", args=[obj.pk])
    assert admin_client.post(url, {**data, "_save": "Save"}).status_code == 302
    obj.refresh_from_db()
    assert getattr(obj, f"{field}_id") == original


def _new_referee(tournament, text):
    return Referee(tournament=tournament, first_name="Ada", last_name="Lovelace", notes=text)


def _new_conflict(tournament, text):
    return RefereeTeamConflict(
        referee=factories.RefereeFactory(tournament=tournament),
        team=TeamFactory(league=LeagueFactory(tournament=tournament)),
        reason=text,
    )


HOST_ONLY = {"notes": (Referee, _new_referee), "reason": (RefereeTeamConflict, _new_conflict)}


def test_conflict_changelist_does_not_expose_reason(admin_client):
    factories.RefereeTeamConflictFactory(reason="long sensitive note")
    response = admin_client.get(reverse("admin:soccer_refereeteamconflict_changelist"))
    assert b"long sensitive note" not in response.content
