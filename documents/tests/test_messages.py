"""Task 10: reminders from the hub and Status open main's compose; the hand-in link message is gone."""

import datetime
import json

import pytest
from django.core import mail
from django.urls import reverse

from core.audience import to_values
from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.models import (
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
    Submission,
)
from documents.tests.factories import seed_standard
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory()
    se = LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type="soccer")
    for league in (se, rl):
        seed_standard(league)
    a = TeamFactory(league=se, name="Alpha")
    b = TeamFactory(league=se, name="Beta")
    r = TeamFactory(league=rl, name="Rescuers")
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    return {"t": tournament, "se": se, "rl": rl, "a": a, "b": b, "r": r, "host": host}


_world = module_world(build)


@pytest.fixture
def world(client, _world):
    client.force_login(_world["host"])
    return _world


def _compose(world):
    return reverse("tournament:mail_compose", kwargs={"slug": world["t"].slug})


def _status(world):
    return reverse("documents:submissions", kwargs={"slug": world["t"].slug})


def _hand_in(team, name="Team description paper"):
    document = team.league.documents.get(name=name)
    return Submission.objects.create(
        team=team,
        document=document,
        submitted_at=datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC),
    )


def _assign(world, league, user, team_name, *, done=False):
    """``user`` reviews the league's TDP; ``team_name`` handed in and the review is open."""
    team = next(t for t in (world["a"], world["b"], world["r"]) if t.name == team_name)
    submission = _hand_in(team)
    block = ReviewBlock.objects.filter(document=submission.document).first()
    question = ReviewQuestion.objects.filter(review_block=block).first()
    ReviewAssignment.objects.get_or_create(
        review_block=block, reviewer=Reviewer.objects.get_or_create(user=user, league=league)[0]
    )
    Review.objects.create(
        submission=submission,
        reviewer=user,
        scores={str(question.pk): 1},
        submitted_at=datetime.datetime(2027, 3, 2, tzinfo=datetime.UTC) if done else None,
    )


def test_reminders_reach_the_reviewers_and_contacts_who_owe_something(client, world):
    from core.mail.recipients import open_reviews

    se_user, rl_user = UserFactory(), UserFactory()
    for user in (se_user, rl_user):
        give_permission(user, world["t"], "soccer.reviewer")
    _assign(world, world["se"], se_user, "Alpha")
    _assign(world, world["rl"], rl_user, "Rescuers")

    everyone = client.get(_status(world)).context["remind_reviewers_url"]
    assert f"{se_user.pk}" in everyone and f"{rl_user.pk}" in everyone

    url = client.get(_status(world), {"r_league": world["rl"].pk}).context["remind_reviewers_url"]
    assert f"league={world['rl'].pk}" in url
    page = client.get(url)
    rule = json.loads(page.context["rule_json"])
    assert rule["audience"]["people"] == [rl_user.pk]
    assert "${open_reviews}" in page.context["form"].initial["html_body"]

    data = {
        "subject": page.context["form"].initial["subject"],
        "html_body": page.context["form"].initial["html_body"],
        "audience": to_values(rule["audience"]),
        "handin": "any",
        "teams_shown": "1",
        "action": "send_now",
        "review_league": world["rl"].pk,
    }
    confirm = client.post(_compose(world), data)
    data["confirm_recipients"] = confirm.context["recipient_count"]
    assert client.post(_compose(world), data).status_code == 302
    assert [m.to[0] for m in mail.outbox] == [rl_user.email]
    assert "Team description paper (Rescuers)" in mail.outbox[0].body
    assert "Alpha" not in mail.outbox[0].body

    named = open_reviews({"reviews": {"leagues": [world["se"].pk], "item": None}}, world["t"])
    assert "Alpha" in named[se_user.email.lower()]
    # A sender whose requested leagues are all outside their scope keeps an empty list:
    # that names no review, never the whole tournament's.
    assert open_reviews({"reviews": {"leagues": [], "item": None}}, world["t"]) == {}
