"""Task 10: reminders from the hub and Status open main's compose; the hand-in link message is gone."""

import datetime
import json

import pytest
from django.core import mail
from django.urls import reverse

from core.audience import to_values
from core.mail_models import MailTemplate
from core.models import StaffGrant, TeamContact, TournamentMembership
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

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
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
    client.force_login(host)
    return {"t": tournament, "se": se, "rl": rl, "a": a, "b": b, "r": r, "host": host}


def _compose(world):
    return reverse("tournament:mail_compose", kwargs={"slug": world["t"].slug})


def _hub(world):
    return reverse("documents:hub", kwargs={"slug": world["t"].slug})


def _status(world):
    return reverse("documents:submissions", kwargs={"slug": world["t"].slug})


def _hand_in(team, name="Team description paper"):
    document = team.league.documents.get(name=name)
    return Submission.objects.create(
        team=team,
        document=document,
        submitted_at=datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC),
    )


def test_send_reminder_prefills_missing_teams(client, world):
    for document in world["se"].documents.all():
        _hand_in(world["b"], document.name)
    html = client.get(_hub(world)).content.decode()
    link = f"{_compose(world)}?purpose=handin_reminder&amp;league={world['se'].pk}"
    assert link in html
    page = client.get(_compose(world), {"purpose": "handin_reminder", "league": world["se"].pk})
    rule = json.loads(page.context["rule_json"])
    assert rule["handin"] == "missing"
    assert rule["audience"]["sections"][0]["leagues"] == [world["se"].pk]
    assert page.context["form"].initial["purpose"] == "handin_reminder"
    recipients = client.post(
        reverse("tournament:mail_recipients", kwargs={"slug": world["t"].slug}),
        {"audience": to_values(rule["audience"]), "handin": "missing"},
    ).content.decode()
    assert "Alpha" in recipients and "Beta" not in recipients


def test_message_selected_teams_prefills_ticked(client, world):
    html = client.get(_status(world)).content.decode()
    assert "Message the selected teams" in html
    assert f'action="{_compose(world)}"' in html
    page = client.get(
        _compose(world),
        {"purpose": "handin_reminder", "teams": [world["a"].pk, world["r"].pk]},
    )
    rule = json.loads(page.context["rule_json"])
    ticked = sorted(t for s in rule["audience"]["sections"] for t in s["teams"])
    assert ticked == sorted([world["a"].pk, world["r"].pk])
    assert rule["handin"] == "any"
    assert page.context["form"].initial["purpose"] == "handin_reminder"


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


def test_remind_reviewers_follows_status_filter(client, world):
    se_user, rl_user = UserFactory(), UserFactory()
    for user in (se_user, rl_user):
        StaffGrant.objects.create(user=user, tournament=world["t"], role="soccer.reviewer")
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


def test_remind_reviewers_ignores_people_who_owe_nothing(client, world):
    stranger = UserFactory()
    TournamentMembership.objects.create(user=stranger, tournament=world["t"], role="host")
    page = client.get(_compose(world), {"reviewers": str(stranger.pk)})
    assert json.loads(page.context["rule_json"])["audience"]["people"] == []


def test_handin_link_purpose_gone(client, world):
    assert [value for value, _ in MailTemplate.Purpose.choices] == ["handin_reminder"]
    page = client.get(_compose(world), {"purpose": "handin_link"})
    assert page.context["form"].initial.get("purpose") in (None, "")
    assert not MailTemplate.objects.filter(purpose="handin_link").exists()
    texts = client.get(
        reverse("tournament:mail_template_list", kwargs={"slug": world["t"].slug})
    ).content.decode()
    assert "Document link" not in texts and "private link" not in texts


def test_no_unlinked_buttons_left(client, world):
    for url in (_hub(world), _status(world)):
        assert "not yet linked" not in client.get(url).content.decode()


def test_reminder_text_names_the_plain_portal_url(world):
    from core.mail_texts import ensure_mail_texts

    text = ensure_mail_texts(world["t"])["handin_reminder"]
    assert "${portal_url}" in text.html_body and "private" not in text.html_body.lower()


def test_contact_reminder_carries_the_portal_url(client, world):
    TeamContact.objects.create(team=world["a"], email="m@x.test", kind="mentor")
    audience = {
        "sections": [
            {
                "kind": "teams",
                "discipline": "soccer",
                "leagues": [world["se"].pk],
                "contacts": ["mentor"],
            }
        ]
    }
    page = client.get(_compose(world), {"purpose": "handin_reminder", "teams": [world["a"].pk]})
    data = {
        "subject": page.context["form"].initial["subject"],
        "html_body": page.context["form"].initial["html_body"],
        "audience": to_values(audience),
        "handin": "any",
        "teams_shown": "1",
        "teams": [world["a"].pk],
        "action": "send_now",
    }
    confirm = client.post(_compose(world), data)
    if confirm.status_code == 200:
        data["confirm_recipients"] = confirm.context["recipient_count"]
        client.post(_compose(world), data)
    assert len(mail.outbox) == 1
    assert "/mail/click/" in mail.outbox[0].alternatives[0][0] or "http" in mail.outbox[0].body


def test_open_reviews_with_every_league_taken_away_names_none(world):
    from core.mail_recipients import open_reviews

    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=world["t"], role="soccer.reviewer")
    _assign(world, world["se"], user, "Alpha")

    named = open_reviews({"reviews": {"leagues": [world["se"].pk], "item": None}}, world["t"])
    assert "Alpha" in named[user.email.lower()]
    # A sender whose requested leagues are all outside their scope keeps an empty list:
    # that names no review, never the whole tournament's.
    assert open_reviews({"reviews": {"leagues": [], "item": None}}, world["t"]) == {}
