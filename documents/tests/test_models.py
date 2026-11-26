"""The documents models: the constraints that keep one league, one name, one hand-in."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import CabinetFile, Document, DocumentType, Submission, items_for_team
from documents.tests.factories import CabinetFileFactory, DocumentFactory, SubmissionFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def test_document_requires_league(tournament):
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.create(tournament=tournament, name="Poster")


def test_document_name_unique_per_league(league):
    DocumentFactory(league=league, name="Poster")
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.create(tournament=league.tournament, league=league, name="Poster")
    other = LeagueFactory(tournament=league.tournament, abbrev="SE", league_type="soccer")
    assert Document.objects.create(tournament=other.tournament, league=other, name="Poster")


def test_template_audience_everyone_or_sport():
    blocks = [{"block_id": "b", "title": "Block", "questions": []}]
    for audience in ("", League.Type.SOCCER, League.Type.RESCUE, League.Type.ONSTAGE):
        DocumentType(name="T", blocks=blocks, audience=audience).full_clean()
    with pytest.raises(ValidationError) as excinfo:
        DocumentType(name="T", blocks=blocks, audience="chess").full_clean()
    assert "audience" in excinfo.value.message_dict


def test_submission_unique_per_team_and_document(league):
    team = TeamFactory(league=league)
    document = DocumentFactory(league=league, name="Poster")
    SubmissionFactory(team=team, document=document)
    with pytest.raises(IntegrityError), transaction.atomic():
        Submission.objects.create(team=team, document=document)
    second = DocumentFactory(league=league, name="Video")
    assert SubmissionFactory(team=team, document=second)


def test_cabinet_file_one_folder(league):
    team = TeamFactory(league=league)
    with pytest.raises(ValidationError):
        CabinetFileFactory(tournament=league.tournament, league=league, team=team)
    folder = CabinetFileFactory(tournament=league.tournament, league=league)
    assert CabinetFile.objects.get() == folder


def test_items_for_team_are_its_leagues_documents(league):
    other = LeagueFactory(tournament=league.tournament, abbrev="SE", league_type="soccer")
    team = TeamFactory(league=league)
    own = DocumentFactory(league=league, name="Poster")
    off = DocumentFactory(league=league, name="Video", requirement="off")
    DocumentFactory(league=other, name="Poster")
    assert set(items_for_team(team)) == {own, off}
    assert set(items_for_team(team, on=True)) == {own}


def test_reviewer_rows_mirror_grants_and_revoke(tournament):
    from core.roles import REVIEWER_ROLES
    from core.tests.factories import UserFactory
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


@pytest.mark.parametrize("status", ["applied", "declined"])
def test_an_applicant_with_a_reviewer_role_gets_no_reviewer_rows(tournament, status):
    from core.models import RoleAssignment
    from core.people.service import permission_role
    from core.tests.factories import PersonFactory, UserFactory
    from documents.models import Reviewer, sync_reviewer_rows

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    person = PersonFactory(tournament=tournament, user=user, status=status)
    role = permission_role(tournament, "rescue.reviewer")
    RoleAssignment.objects.create(person=person, role=role)
    sync_reviewer_rows(person, role)
    assert not Reviewer.objects.filter(user=user).exists()


def test_a_person_without_an_account_gets_no_reviewer_rows(tournament):
    from core.models import RoleAssignment
    from core.people.service import permission_role
    from core.tests.factories import PersonFactory
    from documents.models import Reviewer, sync_reviewer_rows

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    person = PersonFactory(tournament=tournament)
    role = permission_role(tournament, "rescue.reviewer")
    RoleAssignment.objects.create(person=person, role=role)
    sync_reviewer_rows(person, role)
    assert not Reviewer.objects.exists()


def test_a_league_created_after_a_reviewer_grant_gets_the_reviewers_rows(tournament):
    from core.roles import REVIEWER_ROLES
    from core.tests.factories import UserFactory
    from documents.models import Reviewer

    user = UserFactory()
    give_permission(user, tournament, REVIEWER_ROLES[League.Type.SOCCER])
    created = LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")
    assert Reviewer.objects.filter(user=user, league=created).exists()
