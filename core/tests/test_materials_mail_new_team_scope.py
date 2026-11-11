"""The material hub's new-team action must not select teams already contacted."""

import html
import json
import re

import pytest
from django.core import mail

from core.audience import to_values
from core.mail_models import OutboundEmail
from core.mail_recipients import evaluate
from rescue.tests.test_mail_texts import _compose, _hub, _team
from rescue.tests.test_mail_texts import host as host
from rescue.tests.test_mail_texts import league as league
from rescue.tests.test_mail_texts import tournament as tournament

pytestmark = pytest.mark.django_db


def _send_initial_selection(client, tournament, page):
    rule = json.loads(page.context["rule_json"])
    initial = page.context["form"].initial
    selected = [hit.team.pk for hit in evaluate(rule, tournament=tournament).teams]
    data = {
        "subject": initial["subject"],
        "html_body": initial["html_body"],
        "purpose": initial["purpose"],
        "audience": to_values(rule["audience"]),
        "handin": rule["handin"],
        "teams_shown": "1",
        "teams": selected,
        "action": "send_now",
    }
    result = client.post(_compose(tournament), data)
    if result.status_code == 200 and result.context.get("recipient_count"):
        data["confirm_recipients"] = result.context["recipient_count"]
        result = client.post(_compose(tournament), data)
    assert result.status_code == 302, result.content
    return selected


def test_hub_new_team_action_selects_and_sends_only_the_new_team(client, tournament, league, host):
    alpha, beta = _team(league, "Alpha"), _team(league, "Beta")
    first = client.get(_compose(tournament), {"purpose": "handin_link", "league": league.pk})
    assert set(_send_initial_selection(client, tournament, first)) == {alpha.pk, beta.pk}
    assert len(mail.outbox) == 2
    earlier = set(OutboundEmail.objects.values_list("pk", flat=True))
    gamma = _team(league, "Gamma")
    hub = client.get(_hub(tournament)).content.decode()
    link = re.search(r'href="([^"]+)"[^>]*>Send to the 1 new team</a>', hub)
    assert link, hub
    page = client.get(html.unescape(link.group(1)))
    mail.outbox.clear()

    selected = _send_initial_selection(client, tournament, page)

    actual = {
        "selected": set(selected),
        "sent_teams": set(
            OutboundEmail.objects.exclude(pk__in=earlier).values_list("team_id", flat=True)
        ),
        "delivered_to": {message.to[0] for message in mail.outbox},
    }
    assert actual == {
        "selected": {gamma.pk},
        "sent_teams": {gamma.pk},
        "delivered_to": {"gamma@example.test"},
    }


def test_whole_league_prefill_still_selects_all_teams_without_an_explicit_subset(
    client, tournament, league, host
):
    teams = {_team(league, "Alpha").pk, _team(league, "Beta").pk}
    page = client.get(_compose(tournament), {"purpose": "handin_link", "league": league.pk})
    rule = json.loads(page.context["rule_json"])
    assert {hit.team.pk for hit in evaluate(rule, tournament=tournament).teams} == teams
