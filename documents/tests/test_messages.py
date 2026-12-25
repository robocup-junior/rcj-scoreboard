"""Task 10: reminders from the hub and Status open main's compose; the hand-in link message is gone."""

import datetime
import json

import pytest
from django.core import mail

from core.audience import Audience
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
from tests.helpers import give_permission, make_caller, url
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
    host = make_caller("host", tournament)
    return {"t": tournament, "se": se, "rl": rl, "a": a, "b": b, "r": r, "host": host}


_world = module_world(build)


@pytest.fixture
def world(client, _world):
    client.force_login(_world["host"])
    return _world


def _hand_in(team, name="Team description paper"):
    document = team.league.documents.get(name=name)
    return Submission.objects.create(
        team=team,
        document=document,
        submitted_at=datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC),
    )


@pytest.mark.sweep
def test_hand_in_reminders_prefill_the_compose_page_with_who_is_missing_or_ticked(client, world):
    for document in world["se"].documents.all():
        _hand_in(world["b"], document.name)
    html = client.get(url("documents:hub", world["t"])).content.decode()
    link = f"{url('mail_compose', world['t'])}?purpose=handin_reminder&amp;league={world['se'].pk}"
    assert link in html
    page = client.get(
        url("mail_compose", world["t"]),
        {"purpose": "handin_reminder", "league": world["se"].pk},
    )
    rule = json.loads(page.context["rule_json"])
    assert rule["handin"] == "missing"
    assert rule["audience"]["sections"][0]["leagues"] == [world["se"].pk]
    assert page.context["form"].initial["purpose"] == "handin_reminder"
    recipients = client.post(
        url("mail_recipients", world["t"]),
        {"audience": Audience.from_json(rule["audience"]).to_values(), "handin": "missing"},
    ).content.decode()
    assert "Alpha" in recipients and "Beta" not in recipients

    html = client.get(url("documents:submissions", world["t"])).content.decode()
    assert "Message the selected teams" in html
    assert f'action="{url("mail_compose", world["t"])}"' in html
    page = client.get(
        url("mail_compose", world["t"]),
        {"purpose": "handin_reminder", "teams": [world["a"].pk, world["r"].pk]},
    )
    rule = json.loads(page.context["rule_json"])
    ticked = sorted(t for s in rule["audience"]["sections"] for t in s["teams"])
    assert ticked == sorted([world["a"].pk, world["r"].pk])
    assert rule["handin"] == "any"
    assert page.context["form"].initial["purpose"] == "handin_reminder"

    stranger = make_caller("host", world["t"])
    page = client.get(url("mail_compose", world["t"]), {"reviewers": str(stranger.pk)})
    assert json.loads(page.context["rule_json"])["audience"]["people"] == [], (
        "remind reviewers ignores people who owe nothing"
    )

    from core.mail.texts import DEFAULTS, ensure_texts

    text = ensure_texts(world["t"], DEFAULTS)["handin_reminder"]
    assert "${portal_url}" in text.html_body and "private" not in text.html_body.lower()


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

    everyone = client.get(url("documents:submissions", world["t"])).context["remind_reviewers_url"]
    assert f"{se_user.pk}" in everyone and f"{rl_user.pk}" in everyone

    page_url = client.get(
        url("documents:submissions", world["t"]),
        {"r_league": world["rl"].pk},
    ).context["remind_reviewers_url"]
    assert f"league={world['rl'].pk}" in page_url
    page = client.get(page_url)
    rule = json.loads(page.context["rule_json"])
    assert rule["audience"]["people"] == [rl_user.pk]
    assert "${open_reviews}" in page.context["form"].initial["html_body"]

    data = {
        "subject": page.context["form"].initial["subject"],
        "html_body": page.context["form"].initial["html_body"],
        "audience": Audience.from_json(rule["audience"]).to_values(),
        "handin": "any",
        "action": "send_now",
        "review_league": world["rl"].pk,
    }
    confirm = client.post(url("mail_compose", world["t"]), data)
    data["confirm_recipients"] = confirm.context["recipient_count"]
    assert client.post(url("mail_compose", world["t"]), data).status_code == 302
    assert [m.to[0] for m in mail.outbox] == [rl_user.email]
    assert "Team description paper (Rescuers)" in mail.outbox[0].body
    assert "Alpha" not in mail.outbox[0].body

    named = open_reviews({"reviews": {"leagues": [world["se"].pk], "item": None}}, world["t"])
    assert "Alpha" in named[se_user.email.lower()]
    # A sender whose requested leagues are all outside their scope keeps an empty list:
    # that names no review, never the whole tournament's.
    assert open_reviews({"reviews": {"leagues": [], "item": None}}, world["t"]) == {}
