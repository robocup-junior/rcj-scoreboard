from html.parser import HTMLParser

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
from tests.facets import cases, facet
from tests.helpers import make_scorer

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _schedule_template():
    return TournamentFactory().schedule_template  # created by a post_save signal


class _PostedForm(HTMLParser):
    """What a browser posts for the form ``form_id`` of ``html`` when nothing is touched."""

    def __init__(self, html, form_id):
        super().__init__()
        self.form_id, self.inside, self.select, self.textarea = form_id, False, None, None
        self.data = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = attrs.get("id") == self.form_id
        elif not self.inside:
            return
        elif tag == "input" and attrs.get("name"):
            kind = attrs.get("type")
            if kind in ("checkbox", "radio"):
                if "checked" in attrs:
                    self.data[attrs["name"]] = attrs.get("value") or "on"
            elif kind != "submit":
                self.data[attrs["name"]] = attrs.get("value") or ""
        elif tag == "select":
            self.select = attrs["name"]
        elif tag == "option" and self.select and "selected" in attrs:
            self.data[self.select] = attrs.get("value") or ""
        elif tag == "textarea":
            self.textarea = attrs["name"]
            self.data[self.textarea] = ""

    def handle_data(self, data):
        if self.textarea:
            self.data[self.textarea] += data.removeprefix("\n")

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select":
            self.select = None
        elif tag == "textarea":
            self.textarea = None


def facet_change_form_post_cannot_swap_one_to_one_target(admin_client, model):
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


def facet_stage_autocomplete_filters_by_term_and_league_app(admin_client, field_name):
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


def facet_host_only_field_visibility(field, who, on_change, visible):
    model, new = HOST_ONLY[field]
    tournament = TournamentFactory()
    obj = None
    if on_change:
        obj = new(tournament, "private")
        obj.save()
    fields = admin.site._registry[model].get_fields(_staff_request(who, tournament), obj)
    assert (field in fields) is visible


def facet_save_model_rechecks_host_only_field(field, who, change, kept):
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


def facet_scenarios():
    """Facets of one world: each block runs in a rolled-back savepoint, so setup is built once."""
    for p0 in cases("field", HOST_ONLY):
        for p1 in cases(
            "who, on_change, visible",
            [
                ("superuser", True, True),
                ("host", True, True),
                ("scorer", True, False),
                ("foreign_host", True, False),
                ("foreign_host", False, True),  # the add form has no tournament to check yet
            ],
        ):
            with facet():  # host_only_field_visibility
                facet_host_only_field_visibility(**p0, **p1)
    for p0 in cases("field", HOST_ONLY):
        for p1 in cases(
            "who, change, kept",
            [("foreign_host", False, False), ("host", False, True), ("scorer", True, True)],
        ):
            with facet():  # save_model_rechecks_host_only_field
                facet_save_model_rechecks_host_only_field(**p0, **p1)


def facet_a_match_admin_save_needs_the_tick(admin_client):
    match = factories.MatchFactory(visibility="internal")
    url = reverse("admin:soccer_match_change", args=[match.pk])
    data = _PostedForm(admin_client.get(url).content.decode(), "match_form").data
    data["visibility"] = "published"

    refused = admin_client.post(url, data)
    assert refused.status_code == 200
    assert "data-unchecked-banner" in refused.content.decode()
    assert refused.context["adminform"].form.errors["understood"]
    match.refresh_from_db()
    assert match.visibility == "internal"

    assert admin_client.post(url, {**data, "understood": "on"}).status_code == 302
    match.refresh_from_db()
    assert match.visibility == "published"


def facet_an_admin_delete_needs_the_tick_and_there_is_no_bulk_delete(admin_client, model, factory):
    obj = factory()
    url = reverse(f"admin:soccer_{model._meta.model_name}_delete", args=[obj.pk])
    refused = admin_client.post(url, {"post": "yes"})
    page = refused.content.decode()
    assert refused.status_code == 200
    assert "data-unchecked-banner" in page and "Tick the box to delete." in page
    assert model.objects.filter(pk=obj.pk).exists()

    assert admin_client.post(url, {"post": "yes", "understood": "on"}).status_code == 302
    assert not model.objects.filter(pk=obj.pk).exists()

    request = RequestFactory().get("/")
    request.user = UserFactory(is_superuser=True, is_staff=True)
    assert "delete_selected" not in admin.site._registry[model].get_actions(request)


def facet_conflict_changelist_does_not_expose_reason(admin_client):
    factories.RefereeTeamConflictFactory(reason="long sensitive note")
    response = admin_client.get(reverse("admin:soccer_refereeteamconflict_changelist"))
    assert b"long sensitive note" not in response.content


def facet_admin_refuses_conflict_with_upcoming_assigned_match(admin_client):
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


def facet_conflict_admin_add_uses_single_picklists_and_saves(admin_client):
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
def facet_match_admin_reads_the_posted_stage_id_as_the_form_does(rf, stage, spelling, locks):
    request = rf.post("/", {"stage": spelling.format(stage.pk)})
    expected = stage.league.tournament_id if locks else None
    assert _posted_stage_tournament(request) == expected


def facet_match_admin_add_reports_a_taken_code_on_the_sequence(admin_client):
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


def facet_scenarios_2(admin_client):
    """Facets of one world: each block runs in a rolled-back savepoint, so setup is built once."""
    for p0 in cases("model", ["soccerstageconfig"]):
        with facet(admin_client):  # change_form_post_cannot_swap_one_to_one_target
            facet_change_form_post_cannot_swap_one_to_one_target(admin_client, **p0)
    for p0 in cases("field_name", ["stage"]):
        with facet(admin_client):  # stage_autocomplete_filters_by_term_and_league_app
            facet_stage_autocomplete_filters_by_term_and_league_app(admin_client, **p0)
    with facet(admin_client):  # a_match_admin_save_needs_the_tick
        facet_a_match_admin_save_needs_the_tick(admin_client)
    for p0 in cases(
        ("model", "factory"),
        [(Match, factories.MatchFactory)],
    ):
        with facet(admin_client):  # an_admin_delete_needs_the_tick_and_there_is_no_bulk_delete
            facet_an_admin_delete_needs_the_tick_and_there_is_no_bulk_delete(admin_client, **p0)
    with facet(admin_client):  # conflict_changelist_does_not_expose_reason
        facet_conflict_changelist_does_not_expose_reason(admin_client)
    with facet(admin_client):  # admin_refuses_conflict_with_upcoming_assigned_match
        facet_admin_refuses_conflict_with_upcoming_assigned_match(admin_client)
    with facet(admin_client):  # conflict_admin_add_uses_single_picklists_and_saves
        facet_conflict_admin_add_uses_single_picklists_and_saves(admin_client)
    with facet(admin_client):  # match_admin_add_reports_a_taken_code_on_the_sequence
        facet_match_admin_add_reports_a_taken_code_on_the_sequence(admin_client)


@pytest.mark.django_db
def test_scenarios_part_1(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 1 of 2.)"""
    with facet(request) as get:  # scenarios_2
        facet_scenarios_2(admin_client=get("admin_client"))


@pytest.mark.django_db
def test_scenarios_part_2(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 2 of 2.)"""
    with facet(request) as get:  # scenarios
        facet_scenarios()
    for p0 in cases(
        ("spelling", "locks"), [("²", False), (" {} ", True), ("{}", True), ("", False)]
    ):
        with facet(request) as get:  # match_admin_reads_the_posted_stage_id_as_the_form_does
            facet_match_admin_reads_the_posted_stage_id_as_the_form_does(
                rf=get("rf"), stage=get("stage"), **p0
            )
