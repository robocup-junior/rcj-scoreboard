"""PostgreSQL race: a decision waits on the tournament lock while an organizer changes who may
decide (#686). The decide view checks the decider before it takes the lock, so it must work
out who the decider is again once it holds the lock."""

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.urls import reverse

from core.models import Tournament
from core.tests.factories import make_applicant
from tests.helpers import decide_data, make_caller, race

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


def test_a_peer_whose_peer_approval_is_switched_off_while_she_waits_decides_nothing(tournament):
    tournament.volunteers_may_decide_requests = True
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    peer = Client()
    peer.force_login(make_caller("soccer.inspector", tournament))
    person = make_applicant(tournament=tournament)
    url = reverse(
        "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    body = decide_data(person, "approve")

    def switch_peers_off():
        locked = Tournament.objects.get(pk=tournament.pk)  # this thread holds its lock
        locked.volunteers_may_decide_requests = False
        locked.save(update_fields=["volunteers_may_decide_requests", "updated_at"])

    response = race(
        tournament, lambda: peer.post(url, body), archive=False, while_blocked=switch_peers_off
    )
    said = " ".join(str(message) for message in get_messages(response.wsgi_request))
    assert "What you may do with the application from" in said
    person.refresh_from_db()
    assert person.status == "applied"
    assert not person.application_decisions.exists()
