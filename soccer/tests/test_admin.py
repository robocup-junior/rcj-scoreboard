import pytest
from django.contrib import admin
from django.forms.models import model_to_dict
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from rescue.tests.factories import RescueRunFactory
from soccer.admin import _posted_stage_tournament
from soccer.models import (
    Match,
    RefereeTeamConflict,
)
from soccer.tests import factories
from tests.audit_guard import unlogged_writes
from tests.helpers import make_scorer

pytestmark = pytest.mark.django_db


def _schedule_template():
    return TournamentFactory().schedule_template  # created by a post_save signal


@pytest.mark.parametrize(
    "model, factory",
    [
        ("soccerstageconfig", factories.SoccerStageConfigFactory),
        ("fieldavailability", factories.FieldAvailabilityFactory),
        ("referee", factories.RefereeFactory),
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


@pytest.mark.parametrize("model", ["soccerstageconfig", "scheduletemplate"])
def test_change_form_post_cannot_swap_one_to_one_target(admin_client, model):
    if model == "soccerstageconfig":
        obj = factories.SoccerStageConfigFactory()
        field, original = "stage", obj.stage_id
        data = {
            "stage": StageFactory().pk,
            "rr_legs": obj.rr_legs,
            "knockout_format": obj.knockout_format,
            "takes_from_place": 1,
        }
    else:
        obj = _schedule_template()
        field, original = "tournament", obj.tournament_id
        data = {
            "tournament": TournamentFactory().pk,
            "default_match_duration": "00:25:00",
            "default_period_duration": "00:10:00",
            "default_half_time_duration": "00:05:00",
            "referees_per_match": 1,
            "rest_threshold_minutes": 30,
            "transition_minutes": 15,
            "autoplace_enabled": "on",
        }
    url = reverse(f"admin:soccer_{model}_change", args=[obj.pk])
    assert admin_client.post(url, {**data, "_save": "Save"}).status_code == 302
    obj.refresh_from_db()
    assert getattr(obj, f"{field}_id") == original


@pytest.mark.parametrize("field_name", ["stage", "seed_source_stage"])
def test_stage_autocomplete_filters_by_term_and_league_app(admin_client, field_name):
    match = StageFactory(name="Group Round", league_app="soccer")
    other_term = StageFactory(name="Bracket Round", league_app="soccer")
    other_app = StageFactory(name="Group Round", league_app="rescue")
    response = admin_client.get(
        reverse("admin:autocomplete"),
        {
            "app_label": "soccer",
            "model_name": "soccerstageconfig",
            "field_name": field_name,
            "term": "Group",
        },
    )
    ids = {int(row["id"]) for row in response.json()["results"]}
    assert match.pk in ids
    assert not {other_term.pk, other_app.pk} & ids


def _new_conflict(tournament, text):
    return RefereeTeamConflict(
        referee=factories.RefereeFactory(tournament=tournament),
        team=TeamFactory(league=LeagueFactory(tournament=tournament)),
        reason=text,
    )


# A referee's notes are its person's now (Person has no admin); the conflict reason stays.
HOST_ONLY = {"reason": (RefereeTeamConflict, _new_conflict)}


def _staff_request(who, tournament):
    user = UserFactory(is_staff=True, is_superuser=who == "superuser")
    if who == "host":
        TournamentMembershipFactory(user=user, tournament=tournament, role=who)
    elif who == "scorer":
        make_scorer(tournament, user)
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
        ("scorer", True, False),
        ("scorer", False, False),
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
    [("foreign_host", False, False), ("host", False, True), ("scorer", True, True)],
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


def test_admin_refuses_conflict_with_upcoming_assigned_match(admin_client):
    match = factories.MatchFactory(code="X#1:1", scheduled_start=timezone.now())
    ref = factories.RefereeFactory(tournament=match.stage.league.tournament)
    factories.MatchRefereeFactory(match=match, referee=ref)
    data = {"referee": ref.pk, "team": match.home_team_id, "reason": ""}
    response = admin_client.post(reverse("admin:soccer_refereeteamconflict_add"), data)
    assert response.status_code == 200
    assert "X#1:1" in response.content.decode()
    assert not RefereeTeamConflict.objects.exists()

    with unlogged_writes("test data: a completed match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    response = admin_client.post(reverse("admin:soccer_refereeteamconflict_add"), data)
    assert response.status_code == 302
    assert RefereeTeamConflict.objects.count() == 1


def test_conflict_admin_add_uses_single_picklists_and_saves(admin_client):
    team = TeamFactory()
    ref = factories.RefereeFactory(tournament=team.league.tournament)
    url = reverse("admin:soccer_refereeteamconflict_add")
    page = admin_client.get(url).content.decode()
    assert "data-picklist" in page and 'type="radio"' in page and "picklist.js" in page
    # no "+" popup: it could not add its new row to a pick list
    assert 'id="add_id_referee"' not in page and 'id="add_id_team"' not in page
    assert 'role="radiogroup" aria-label="Referee"' in page
    response = admin_client.post(url, {"referee": ref.pk, "team": team.pk, "reason": "x"})
    assert response.status_code == 302
    conflict = RefereeTeamConflict.objects.get()
    assert (conflict.referee, conflict.team) == (ref, team)


# The admin locks the tournament of the posted stage (the race itself is in
# test_match_admin_rename_pg). It reads the id as the form's stage field does: "²" passes
# str.isdigit() but is no integer, and spaces around the id are accepted.
@pytest.mark.parametrize(
    ("spelling", "locks"), [("²", False), (" {} ", True), ("{}", True), ("", False)]
)
def test_match_admin_reads_the_posted_stage_id_as_the_form_does(rf, stage, spelling, locks):
    request = rf.post("/", {"stage": spelling.format(stage.pk)})
    expected = stage.league.tournament_id if locks else None
    assert _posted_stage_tournament(request) == expected


def test_match_admin_add_reports_a_taken_code_on_the_sequence(admin_client):
    tournament = TournamentFactory()
    rescue = LeagueFactory(tournament=tournament, abbrev="IR", league_type="rescue")
    RescueRunFactory(
        stage=StageFactory(league=rescue, league_app="rescue", stage_type="line", order=1)
    )
    rescue.abbrev = "RX"  # renamed in the admin: its run keeps the code it was printed with
    rescue.save()
    stage = StageFactory(league=LeagueFactory(tournament=tournament, abbrev="IR"), order=1)
    url = reverse("admin:soccer_match_add")
    page = admin_client.get(url).context
    fields = list(page["adminform"].form.fields)
    prefix = page["inline_admin_formsets"][0].formset.prefix
    built = factories.MatchFactory.build(stage=stage, sequence=1)
    data = {k: v for k, v in model_to_dict(built, fields=fields).items() if v is not None}
    data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0", "_save": "Save"})

    response = admin_client.post(url, data)

    assert response.status_code == 200
    assert response.context["adminform"].form.errors["sequence"] == [
        "Match code 'IR#1:01' is held by a Rescue run of this tournament."
    ]
    assert not Match.objects.filter(stage=stage).exists()
