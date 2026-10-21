import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.apps import apps
from django.db import transaction

from core.audit import AUDIT_EXEMPT, AuditScopeError, log_change, scoped_models
from core.tests import factories
from rescue.tests import factories as rescue_factories
from soccer.models import MatchCapabilityToken
from soccer.tests import factories as soccer_factories

pytestmark = pytest.mark.django_db


def test_every_registered_model_is_scoped():
    assert set(auditlog.get_models()) <= set(scoped_models())
    assert MatchCapabilityToken in scoped_models()


def test_audit_exempt_models_are_real_and_unregistered():
    # Personal UI state is exempt on purpose; the exemption must name a live, unaudited model.
    assert "core.userpreference" in AUDIT_EXEMPT
    for label in AUDIT_EXEMPT:
        model = apps.get_model(label)
        assert model not in auditlog.get_models()
        assert model not in scoped_models()


# (factory, how to reach the tournament from the object, a CharField to rename or None)
STAMPED = [
    (factories.TournamentFactory, lambda o: o, "name"),
    (factories.LeagueFactory, lambda o: o.tournament, "name"),
    (factories.StageFactory, lambda o: o.league.tournament, "name"),
    (factories.TeamFactory, lambda o: o.league.tournament, "name"),
    (factories.StageEntryFactory, lambda o: o.stage.league.tournament, None),
    (factories.StageRoundFactory, lambda o: o.stage.league.tournament, None),
    (factories.FieldFactory, lambda o: o.tournament, "name"),
    (soccer_factories.MatchFactory, lambda o: o.stage.league.tournament, "comment"),
    (soccer_factories.ScheduleTemplateFactory, lambda o: o.tournament, None),
    (soccer_factories.LeagueInspectionProfileFactory, lambda o: o.league.tournament, None),
    (soccer_factories.RobotFactory, lambda o: o.team.league.tournament, None),
    (soccer_factories.ModuleFactory, lambda o: o.tournament, None),
    (soccer_factories.InspectionFactory, lambda o: o.robot.team.league.tournament, None),
    (soccer_factories.RobotPhotoFactory, lambda o: o.robot.team.league.tournament, None),
    (soccer_factories.RefereeFactory, lambda o: o.tournament, "first_name"),
    (soccer_factories.RefereeAvailabilityFactory, lambda o: o.referee.tournament, None),
    (soccer_factories.RefereeLeagueEligibilityFactory, lambda o: o.referee.tournament, None),
    (soccer_factories.RefereeTeamConflictFactory, lambda o: o.referee.tournament, None),
    (soccer_factories.MatchRefereeFactory, lambda o: o.match.stage.league.tournament, None),
    (rescue_factories.RescueRoundFactory, lambda o: o.tournament, "name"),
    (rescue_factories.RescueFieldFactory, lambda o: o.tournament, "name"),
    (rescue_factories.RescueMapFactory, lambda o: o.stage.league.tournament, "name"),
    (rescue_factories.RescueRunFactory, lambda o: o.stage.league.tournament, None),
]


@pytest.mark.parametrize(
    ("factory", "tournament_of", "rename"),
    STAMPED,
    ids=[f._meta.model.__name__ for f, _, _ in STAMPED],
)
def test_create_update_delete_are_stamped(factory, tournament_of, rename):
    obj = factory()
    tournament_pk = tournament_of(obj).pk
    if rename:
        setattr(obj, rename, "Renamed")
        obj.save()

    entries = LogEntry.objects.get_for_object(obj)
    expected = (
        {LogEntry.Action.CREATE, LogEntry.Action.UPDATE} if rename else {LogEntry.Action.CREATE}
    )
    assert {e.action for e in entries} == expected
    assert all(e.additional_data["tournament_id"] == tournament_pk for e in entries)

    model, pk = type(obj), obj.pk
    obj.delete()
    deletion = LogEntry.objects.get_for_model(model).get(
        object_pk=str(pk), action=LogEntry.Action.DELETE
    )
    assert deletion.additional_data["tournament_id"] == tournament_pk


def test_cascade_delete_entries_are_scoped():
    league = factories.LeagueFactory()
    # A placeholder match: team FKs are PROTECT, so a played one would block the cascade.
    soccer_factories.MatchFactory(
        stage=factories.StageFactory(league=league), home_team=None, away_team=None
    )
    factories.TeamFactory(league=league)
    last_pk = LogEntry.objects.latest("pk").pk

    league.delete()

    deletes = LogEntry.objects.filter(pk__gt=last_pk, action=LogEntry.Action.DELETE)
    # The league, its stage, the match and the team.
    assert deletes.count() == 4
    assert {e.additional_data["tournament_id"] for e in deletes} == {league.tournament_id}


def test_unscoped_entry_is_refused():
    region = factories.RegionFactory()
    before = LogEntry.objects.count()
    with pytest.raises(AuditScopeError), transaction.atomic():
        LogEntry.objects.log_create(region, action=LogEntry.Action.CREATE, changes={})
    assert LogEntry.objects.count() == before


def test_moving_object_to_other_tournament_raises():
    team = factories.TeamFactory()
    team.league = factories.LeagueFactory()
    with pytest.raises(AuditScopeError):
        team.save()


def test_moving_object_within_tournament_is_allowed():
    team = factories.TeamFactory()
    team.league = factories.LeagueFactory(tournament=team.league.tournament)
    team.save()


def test_log_change_merges_extra_data():
    match = soccer_factories.MatchFactory()
    entry = log_change(match, action=LogEntry.Action.UPDATE, changes={}, extra={"event": "x"})
    assert entry.additional_data == {
        "event": "x",
        "tournament_id": match.stage.league.tournament_id,
    }

    with pytest.raises(AuditScopeError):
        log_change(match, action=LogEntry.Action.UPDATE, changes={}, extra={"tournament_id": 1})
