"""Conflict tokens refuse a second editor without changing the current row."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.concurrency import Stale
from core.fields.locations import room
from core.models import TeamEvent

pytestmark = pytest.mark.django_db


def make_item(tournament):
    now = timezone.now()
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Poster",
        starts_at=now,
        ends_at=now + datetime.timedelta(minutes=20),
    )
    item.fields.set([room(tournament, "Hall")])
    return item


def test_the_stale_sentence_says_just_now_and_one_minute_and_names_every_item(tournament):
    """RA-S8: no "0 minutes ago" / "1 minutes ago"; a list names all refused items."""
    from auditlog.models import LogEntry

    first, second = make_item(tournament), make_item(tournament)
    first.name = "First"
    first.save()
    second.name = "Second"
    second.save()
    assert "changed by" in str(Stale(first)) and "just now" in str(Stale(first))
    assert "0 minutes" not in str(Stale(first))
    LogEntry.objects.filter(object_pk=str(first.pk)).update(
        timestamp=timezone.now() - datetime.timedelta(minutes=1, seconds=5)
    )
    assert "1 minute ago" in str(Stale(first)) and "1 minutes" not in str(Stale(first))
    LogEntry.objects.filter(object_pk=str(first.pk)).update(
        timestamp=timezone.now() - datetime.timedelta(minutes=7, seconds=5)
    )
    assert "7 minutes ago" in str(Stale(first))
    both = str(Stale(first, second))
    assert "First" in both and "Second" in both and both.count("Nothing was saved.") == 1


def test_a_browser_tab_opened_before_the_guard_cannot_overwrite_a_role(host_client, tournament):
    from core.tests.factories import RoleFactory

    role = RoleFactory(tournament=tournament, name="Welcome")
    url = reverse("tournament:role_edit", kwargs={"slug": tournament.slug, "pk": role.pk})
    page = host_client.get(url)
    response = host_client.post(
        url,
        {
            "name": "Older tab",
            "position": 3,
            "csrfmiddlewaretoken": str(page.context["csrf_token"]),
        },
    )
    assert response.status_code == 409
    assert not response.context["form"]["token"].value()
    role.refresh_from_db()
    assert role.name == "Welcome"
