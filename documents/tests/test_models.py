"""The documents models: the constraints that keep one league, one name, one hand-in."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import Document, DocumentType, Submission, items_for_team
from documents.tests.factories import DocumentFactory, SubmissionFactory
from tests.helpers import give_permission

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def test_the_constraints_keep_one_league_one_name_one_hand_in(tournament, league):
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.create(tournament=tournament, name="Poster")

    DocumentFactory(league=league, name="Poster")
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.create(tournament=league.tournament, league=league, name="Poster")
    other = LeagueFactory(tournament=league.tournament, abbrev="SE", league_type="soccer")
    assert Document.objects.create(tournament=other.tournament, league=other, name="Poster")

    blocks = [{"block_id": "b", "title": "Block", "questions": []}]
    for audience in ("", League.Type.SOCCER, League.Type.RESCUE, League.Type.ONSTAGE):
        DocumentType(name="T", blocks=blocks, audience=audience).full_clean()
    with pytest.raises(ValidationError) as excinfo:
        DocumentType(name="T", blocks=blocks, audience="chess").full_clean()
    assert "audience" in excinfo.value.message_dict

    team = TeamFactory(league=league)
    document = Document.objects.get(league=league, name="Poster")
    SubmissionFactory(team=team, document=document)
    with pytest.raises(IntegrityError), transaction.atomic():
        Submission.objects.create(team=team, document=document)
    second = DocumentFactory(league=league, name="Video", requirement="off")
    assert SubmissionFactory(team=team, document=second)

    assert set(items_for_team(team)) == {document, second}
    assert set(items_for_team(team, on=True)) == {document}


def test_reviewer_rows_follow_grants_leagues_and_accounts(tournament):
    from core.models import RoleAssignment
    from core.people.service import permission_role
    from core.roles import REVIEWER_ROLES
    from core.tests.factories import PersonFactory, UserFactory
    from documents.models import Reviewer, sync_reviewer_rows

    rescue_a = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    rescue_b = LeagueFactory(tournament=tournament, abbrev="RM", league_type="rescue")
    soccer = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    user = UserFactory()

    grant = give_permission(user, tournament, REVIEWER_ROLES[League.Type.RESCUE])
    sync_reviewer_rows(grant.person, grant.role)  # idempotent
    assert set(Reviewer.objects.filter(user=user).values_list("league", flat=True)) == {
        rescue_a.pk,
        rescue_b.pk,
    }
    assert not Reviewer.objects.filter(user=user, league=soccer).exists()

    sync_reviewer_rows(grant.person, grant.role, revoked=True)  # still held: kept
    assert Reviewer.objects.filter(user=user).count() == 2

    grant.delete()
    sync_reviewer_rows(grant.person, grant.role, revoked=True)
    assert not Reviewer.objects.filter(user=user).exists()

    for status in ("applied", "declined"):
        applicant = UserFactory()
        person = PersonFactory(tournament=tournament, user=applicant, status=status)
        role = permission_role(tournament, "rescue.reviewer")
        RoleAssignment.objects.create(person=person, role=role)
        sync_reviewer_rows(person, role)
        assert not Reviewer.objects.filter(user=applicant).exists(), status

    nobody = PersonFactory(tournament=tournament)
    role = permission_role(tournament, "rescue.reviewer")
    RoleAssignment.objects.create(person=nobody, role=role)
    sync_reviewer_rows(nobody, role)
    assert not Reviewer.objects.exclude(user=user).exists(), "no account, no reviewer rows"

    later = UserFactory()
    give_permission(later, tournament, REVIEWER_ROLES[League.Type.SOCCER])
    created = LeagueFactory(tournament=tournament, abbrev="SE2", league_type="soccer")
    assert Reviewer.objects.filter(user=later, league=created).exists()
