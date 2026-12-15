import io

import pytest
from django.core.management import call_command

from core.enquiries.models import Enquiry
from core.models import OutboundEmail, Tournament, User
from core.people.approval_models import ApplicationDecision, ApprovalGroupMember
from core.people.consent import PrivacyNotice, consent_record
from core.people.models import Person, RoleAssignment
from core.people.qualifications import PersonQualification, Qualification, RoleRequirement

pytestmark = [pytest.mark.django_db, pytest.mark.xdist_group("seed_demo")]

ROWS = (
    User,
    Person,
    RoleAssignment,
    Qualification,
    PersonQualification,
    RoleRequirement,
    ApprovalGroupMember,
    ApplicationDecision,
    PrivacyNotice,
    Enquiry,
    OutboundEmail,
)


def _counts():
    return {model.__name__: model.objects.count() for model in ROWS}


def test_runs_twice_on_seed_demo_without_changing_anything(settings):
    settings.DEBUG = True
    call_command("seed_demo", stdout=io.StringIO())
    call_command("seed_volunteer_demo", stdout=io.StringIO())
    first = _counts()
    call_command("seed_volunteer_demo", stdout=io.StringIO())
    assert _counts() == first

    t = Tournament.objects.get(slug="demo-open-2027")
    assert t.is_public
    people = {p.user.email: p for p in t.people.filter(user__email__endswith="@example.org")}
    assert people["applicant@example.org"].status == Person.Status.APPLIED
    assert people["applicant@example.org"].qualification_values.count() == 2
    held = people["held@example.org"]
    assert (held.status, held.held_side) == (Person.Status.HELD, "local")
    assert people["volunteer@example.org"].status == Person.Status.APPROVED
    organizer = people["league-organizer@example.org"].assignments.get()
    assert organizer.limited and [lg.name for lg in organizer.leagues.all()] == ["Soccer Vision"]
    # The volunteers answered the older notice; the local approver confirmed the newer one too.
    assert consent_record(people["volunteer@example.org"])["newer"]
    assert not consent_record(people["approver-local@example.org"])["newer"]
    assert User.objects.get(email="applicant@example.org").check_password("demo-pass-221")
