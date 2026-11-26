"""No role is shown a link that refuses it (#239 crawl, #241).

Each caller signs in, opens the tournament dashboard and follows every in-tournament link
two levels deep. A link that answers 403, 404 or bounces to the login page is a dead end
the navigation should not have offered.
"""

import datetime
import re
from collections import deque
from urllib.parse import urlsplit

import pytest
from django.urls import reverse

from core.models import League, StaffGrant, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_scorer

pytestmark = pytest.mark.django_db

_HREF = re.compile(r'href="([^"#]+)')
# Links that act or download rather than show a page.
_SKIP = re.compile(r"logout|/export|\.csv|/download|/print|/ics")
_MAX_REQUESTS = 150
_DEPTH = 2


@pytest.fixture
def world():
    tournament = TournamentFactory(is_public=True)
    so = LeagueFactory(tournament=tournament, abbrev="SO", league_type=League.Type.SOCCER)
    soccer_stage = StageFactory(league=so)
    match = MatchFactory(
        stage=soccer_stage,
        scheduled_start=datetime.datetime.combine(
            tournament.start_date, datetime.time(10), tzinfo=datetime.UTC
        ),
    )
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)
    TeamFactory(league=rl)
    line = StageFactory(league=rl, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE)
    RescueMapFactory(stage=line, is_finished=True)
    RescueMapFactory(stage=line, is_finished=False)
    RescueRunFactory(stage=line, map=RescueMapFactory(stage=line, is_finished=True))
    StageFactory(
        league=rl,
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
    )
    return {"tournament": tournament, "so": so, "rl": rl, "match": match}


def _grant(role):
    def make(world):
        user = UserFactory()
        StaffGrant.objects.create(user=user, tournament=world["tournament"], role=role)
        return user

    return make


def _host(world):
    user = UserFactory()
    TournamentMembership.objects.create(
        user=user, tournament=world["tournament"], role=TournamentMembership.Role.HOST
    )
    return user


def _reviewer(world):
    """A rescue-wide reviewer grant, mirrored into per-league reviewer rows."""
    from documents.models import sync_reviewer_rows

    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=world["tournament"], role="rescue.reviewer")
    sync_reviewer_rows(world["tournament"])
    return user


def _referee(world):
    user = UserFactory()
    referee = RefereeFactory(tournament=world["tournament"], user=user)
    MatchRefereeFactory(match=world["match"], referee=referee)
    return user


CALLERS = {
    "rescue.committee": _grant("rescue.committee"),
    "rescue.judge": _grant("rescue.judge"),
    "soccer.committee": _grant("soccer.committee"),
    "soccer.scorekeeper": _grant("soccer.scorekeeper"),
    "soccer.inspector": _grant("soccer.inspector"),
    "reviewer": _reviewer,
    "referee": _referee,
    "host": _host,
    "former editor (judge + scorekeeper)": lambda world: make_scorer(world["tournament"]),
    "signed-in, no role": lambda world: UserFactory(),
}


def _links(html, prefix):
    for href in _HREF.findall(html):
        path = urlsplit(href).path
        if path.startswith(prefix) and not _SKIP.search(path):
            yield path


def _crawl(client, tournament):
    prefix = f"/t/{tournament.slug}/"
    start = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    login = reverse("accounts:login")

    queue = deque([(start, start, 0)])
    seen = {start}
    dead = []
    while queue and len(seen) <= _MAX_REQUESTS:
        path, found_on, depth = queue.popleft()
        response = client.get(path)
        location = response.get("Location", "")
        if response.status_code in (403, 404) or location.startswith(login):
            dead.append(f"{path} ({response.status_code}) linked from {found_on}")
            continue
        if depth >= _DEPTH or response.status_code != 200:
            continue
        if not response.get("Content-Type", "").startswith("text/html"):
            continue
        for link in _links(response.content.decode(), prefix):
            if link not in seen:
                seen.add(link)
                queue.append((link, path, depth + 1))
    return dead


@pytest.mark.parametrize("caller", list(CALLERS))
def test_no_link_leads_a_role_to_a_refusal(client, world, caller):
    client.force_login(CALLERS[caller](world))
    assert _crawl(client, world["tournament"]) == []


# An account without a link gets a 404 on a private tournament (test_private_tournament.py).
@pytest.mark.parametrize("caller", [c for c in CALLERS if c != "signed-in, no role"])
def test_no_link_leads_a_role_to_a_refusal_in_a_private_tournament(client, world, caller):
    tournament = world["tournament"]
    tournament.is_public = False
    tournament.save(update_fields=["is_public"])
    client.force_login(CALLERS[caller](world))
    assert _crawl(client, tournament) == []
