"""The Roles page's tab bar (core.views.role_setup)."""

import pytest

from core.tests.factories import UserFactory
from core.tests.people_views_helpers import _url
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def test_only_organizers_get_the_qualifications_tab(client, host_client, tournament):
    organizer_tabs = host_client.get(_url("roles", tournament)).context["tabs"]
    assert [t["key"] for t in organizer_tabs] == ["roles", "qualifications", "permissions"]
    chair = UserFactory()
    give_permission(chair, tournament, "rescue.committee")
    client.force_login(chair)
    tabs = client.get(_url("role_permissions", tournament)).context["tabs"]
    assert [t["key"] for t in tabs] == ["roles", "permissions"]
