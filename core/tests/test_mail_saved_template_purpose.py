"""The actual saved-text Use entry retains its purpose through compose and delivery."""

import html
import re

import pytest
from django.urls import reverse

from core.mail_models import MailTemplate, OutboundEmail
from core.mail_texts import ensure_mail_texts
from core.tests.factories import MailTemplateFactory, TeamFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("purpose", ["handin_link", "handin_reminder", ""])
def test_template_use_entry_keeps_saved_purpose_and_ordinary_template_control(
    client, tournament, league, purpose
):
    client.force_login(make_caller("host", tournament))
    template = (
        ensure_mail_texts(tournament)[purpose]
        if purpose
        else MailTemplateFactory(
            tournament=tournament, purpose="", subject="Ordinary", html_body="<p>Ordinary note</p>"
        )
    )
    team = TeamFactory(league=league)
    team.contacts.create(email="mentor@example.test", kind="mentor")
    listing = client.get(reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug}))
    link = re.search(
        r'href="([^"]*\?template=' + str(template.pk) + r')">Use</a>', listing.content.decode()
    )
    assert link
    page = client.get(html.unescape(link.group(1)))
    initial = page.context["form"].initial
    assert initial.get("purpose", "") == purpose
    assert initial["subject"] == template.subject
    data = {
        "teams": [team.pk],
        "subject": initial["subject"],
        "html_body": initial["html_body"],
        "purpose": initial.get("purpose", ""),
    }
    assert (
        client.post(
            reverse("tournament:mail_compose", kwargs={"slug": tournament.slug}), data
        ).status_code
        == 302
    )
    row = OutboundEmail.objects.get(team=team)
    assert row.kind == (purpose or OutboundEmail.Kind.COMPOSE)
    assert row.types == [purpose or OutboundEmail.Kind.COMPOSE]
    assert MailTemplate.objects.get(pk=template.pk).purpose == purpose
