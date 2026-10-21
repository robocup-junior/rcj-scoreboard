import pytest
from django.contrib import admin
from django.test import RequestFactory
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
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
        ("fieldavailability", factories.FieldAvailabilityFactory),
        ("referee", factories.RefereeFactory),
        ("refereeavailability", factories.RefereeAvailabilityFactory),
        ("refereeleagueeligibility", factories.RefereeLeagueEligibilityFactory),
        ("refereeteamconflict", factories.RefereeTeamConflictFactory),
        ("scheduletemplate", _schedule_template),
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


@pytest.mark.parametrize("model", ["soccerstageconfig", "scheduletemplate"])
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


def _staff_request(who, tournament):
    user = UserFactory(is_staff=True, is_superuser=who == "superuser")
    if who in ("host", "editor"):
        TournamentMembershipFactory(user=user, tournament=tournament, role=who)
    elif who == "foreign_host":
        TournamentMembershipFactory(user=user, role="host")
    request = RequestFactory().get("/admin/")
    request.user = user
    return request


@pytest.mark.parametrize("field", HOST_ONLY)
@pytest.mark.parametrize(
    "who, on_change, visible",
    [
        ("superuser", True, True),
        ("superuser", False, True),
        ("host", True, True),
        ("host", False, True),
        ("editor", True, False),
        ("editor", False, False),
        ("foreign_host", True, False),
        ("foreign_host", False, True),  # the add form has no tournament to check yet
        ("staff", True, False),
        ("staff", False, False),
    ],
)
def test_host_only_field_visibility(field, who, on_change, visible):
    model, new = HOST_ONLY[field]
    tournament = TournamentFactory()
    obj = None
    if on_change:
        obj = new(tournament, "private")
        obj.save()
    fields = admin.site._registry[model].get_fields(_staff_request(who, tournament), obj)
    assert (field in fields) is visible


@pytest.mark.parametrize("field", HOST_ONLY)
@pytest.mark.parametrize(
    "who, change, kept",
    [("foreign_host", False, False), ("host", False, True), ("editor", True, True)],
)
def test_save_model_rechecks_host_only_field(field, who, change, kept):
    model, new = HOST_ONLY[field]
    tournament = TournamentFactory()
    obj = new(tournament, "private note")
    if change:
        obj.save()  # on change the field is absent from the form; the stored value must survive
    admin.site._registry[model].save_model(
        _staff_request(who, tournament), obj, form=None, change=change
    )
    obj.refresh_from_db()
    assert getattr(obj, field) == ("private note" if kept else "")


def test_conflict_changelist_does_not_expose_reason(admin_client):
    factories.RefereeTeamConflictFactory(reason="long sensitive note")
    response = admin_client.get(reverse("admin:soccer_refereeteamconflict_changelist"))
    assert b"long sensitive note" not in response.content
