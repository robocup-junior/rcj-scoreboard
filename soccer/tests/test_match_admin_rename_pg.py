"""PostgreSQL race: a match added in the admin while its league is renamed (#651).

The admin form derives the match code from the league's abbrev during validation, before the
save. A rename that commits in between must not leave the match with the old prefix.
"""

import pytest
from django.db import connection
from django.urls import reverse

from core.models import League
from core.tests.factories import LeagueFactory
from soccer.match_codes import renaming_matches
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match
from soccer.models.schedule import ScheduleTemplate
from soccer.tests.factories import make_soccer_stage
from tests.helpers import race_writes

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="needs PG row locks"),
    pytest.mark.sweep,
]


def test_admin_match_add_during_league_rename_takes_the_new_prefix(admin_client, tournament):
    league = LeagueFactory(tournament=tournament, abbrev="OLD")
    stage, _ = make_soccer_stage(STAGE_TYPE_ROUND_ROBIN, league=league)
    ScheduleTemplate.objects.get_or_create(tournament_id=tournament.pk)
    league_pk = league.pk
    payload = {
        "stage": stage.pk,
        "sequence": 1,
        "status": "scheduled",
        "visibility": "internal",
        "understood": "on",
        "match_referees-TOTAL_FORMS": 0,
        "match_referees-INITIAL_FORMS": 0,
        "match_referees-MIN_NUM_FORMS": 0,
        "match_referees-MAX_NUM_FORMS": 1000,
    }

    def rename_while_the_post_waits():
        ScheduleTemplate.objects.select_for_update().get(tournament_id=tournament.pk)
        current = League.objects.get(pk=league_pk)
        with renaming_matches(current):
            current.abbrev = "NEW"
            current.save()

    response = race_writes(
        rename_while_the_post_waits,
        lambda: admin_client.post(reverse("admin:soccer_match_add"), payload),
    )
    assert response.status_code == 302
    league.refresh_from_db()
    match = Match.objects.get()
    assert league.abbrev == "NEW"
    assert match.code.startswith("NEW#"), match.code
