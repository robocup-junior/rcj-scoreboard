"""Real scheduled hand-in compose sends retain their purpose in delivery and to-dos."""

import datetime as dt
import json

import pytest
from django.core import mail
from django.utils import timezone

from core.audience import to_values
from core.mail_models import Mailing, OutboundEmail
from core.models import tournament_tz
from core.notifications import outbox
from rescue.materials import handin_mail_status
from rescue.tests.test_mail_texts import _compose, _hub, _team
from rescue.tests.test_mail_texts import host as host
from rescue.tests.test_mail_texts import league as league
from rescue.tests.test_mail_texts import tournament as tournament
from rescue.tests.test_materials_deadlines import _todo_item

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action", ["send_fixed", "send_rule"])
@pytest.mark.parametrize("purpose", ["handin_link", "handin_reminder", ""])
def test_scheduled_compose_preserves_handin_purpose_and_ordinary_compose_control(
    client, tournament, league, host, settings, action, purpose
):
    settings.PUBLIC_BASE_URL = "https://materials.example.test"
    alpha = _team(league, "Alpha")
    page = client.get(_compose(tournament), {"purpose": "handin_link", "league": league.pk})
    initial = page.context["form"].initial
    rule = json.loads(page.context["rule_json"])
    when = timezone.now() + dt.timedelta(minutes=10)
    data = {
        "subject": initial["subject"],
        "html_body": initial["html_body"],
        "purpose": purpose,
        "audience": to_values(rule["audience"]),
        "handin": "any",
        "teams_shown": "1",
        "teams": [alpha.pk],
        "action": action,
        ("send_at_fixed" if action == "send_fixed" else "send_at_rule"): when.astimezone(
            tournament_tz(tournament)
        ).strftime("%Y-%m-%dT%H:%M"),
    }
    asked = client.post(_compose(tournament), data)
    assert asked.status_code == 200 and asked.context["recipient_count"] == 1
    data["confirm_recipients"] = asked.context["recipient_count"]
    assert client.post(_compose(tournament), data).status_code == 302
    mailing = Mailing.objects.get()
    assert mailing.purpose == purpose and mailing.fixed == (action == "send_fixed")
    assert not OutboundEmail.objects.exists() and not mail.outbox
    expected_teams = {alpha.pk}
    if action == "send_rule":
        expected_teams.add(_team(league, "Beta").pk)

    result = outbox.drain(mailing.send_at)

    rows = OutboundEmail.objects.filter(mailing=mailing)
    assert result.sent == len(expected_teams) == len(mail.outbox)
    assert set(rows.values_list("team_id", flat=True)) == expected_teams
    hub = client.get(_hub(tournament)).content.decode()
    actual = {
        "kinds": set(rows.values_list("kind", flat=True)),
        "types": {tuple(row.types) for row in rows},
        "status": set(rows.values_list("status", flat=True)),
        "hub_count": handin_mail_status(league)["sent_count"],
        "hub_shows_sent": f"to {len(expected_teams)} team" in hub,
        "links_todo": _todo_item(league)[0].state,
    }
    kind = purpose or OutboundEmail.Kind.COMPOSE
    assert actual == {
        "kinds": {kind},
        "types": {(kind,)},
        "status": {"sent"},
        "hub_count": len(expected_teams) if purpose == "handin_link" else 0,
        "hub_shows_sent": purpose == "handin_link",
        "links_todo": "done" if purpose == "handin_link" else "open",
    }
