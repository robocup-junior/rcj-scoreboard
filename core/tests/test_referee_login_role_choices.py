"""Ordinary merge regression: a later authorized host explicitly chooses login roles."""

import pytest
from django.test import Client
from django.urls import reverse

from core.activity.audit import audit_context
from core.models import StaffGrant, TournamentMembership
from core.tests.factories import TournamentFactory, UserFactory
from soccer.referees.account_link import link_referees
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("origin", ["same_host", "other_committee", "unknown"])
def test_explicit_host_edit_uses_the_role_editor_at_first_login(origin):
    tournament = TournamentFactory()
    editor = UserFactory()
    TournamentMembership.objects.create(tournament=tournament, user=editor, role="host")
    creator = editor if origin == "same_host" else UserFactory()
    if origin == "other_committee":
        StaffGrant.objects.create(tournament=tournament, user=creator, role="soccer.committee")
    with audit_context(actor=None if origin == "unknown" else creator):
        referee = RefereeFactory(tournament=tournament, login_email="future@example.test")
    client = Client()
    client.force_login(editor)
    response = client.post(
        reverse("tournament:referee_edit", kwargs={"slug": tournament.slug, "pk": referee.pk}),
        {
            "first_name": referee.first_name,
            "last_name": referee.last_name,
            "active": "on",
            "email": referee.login_email,
            "grant_roles_shown": "1",
            "grant_roles": ["rescue.judge"],
        },
    )
    assert response.status_code == 302
    referee.refresh_from_db()
    assert referee.login_roles == ["rescue.judge"]
    person = UserFactory(email=referee.login_email)
    assert link_referees(person) == 1
    assert set(
        StaffGrant.objects.filter(tournament=tournament, user=person).values_list("role", flat=True)
    ) == {"rescue.judge"}
