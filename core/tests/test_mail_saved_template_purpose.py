"""The actual saved-text Use entry retains its purpose through compose and delivery."""

import html
import re

import pytest
from django.urls import reverse

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.texts import DEFAULTS, ensure_texts
from core.tests.factories import MailTemplateFactory, TeamFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def test_template_use_entry_keeps_saved_purpose_and_ordinary_template_control(
    client, tournament, league
):
    client.force_login(make_caller("host", tournament))
    team = TeamFactory(league=league)
    team.contacts.create(email="mentor@example.test", kind="mentor")
    for purpose in ("handin_reminder", ""):
        template = (
            ensure_texts(tournament, DEFAULTS)[purpose]
            if purpose
            else MailTemplateFactory(
                tournament=tournament,
                purpose="",
                subject="Ordinary",
                html_body="<p>Ordinary note</p>",
            )
        )
        listing = client.get(
            reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug})
        )
        link = re.search(
            r'href="([^"]*\?template=' + str(template.pk) + r')">Use</a>',
            listing.content.decode(),
        )
        assert link, purpose
        page = client.get(html.unescape(link.group(1)))
        initial = page.context["form"].initial
        assert initial.get("purpose", "") == purpose
        assert initial["subject"] == template.subject
        data = {
            "audience": [f"t:{team.pk}"],
            "teams": [team.pk],
            "subject": initial["subject"],
            "html_body": initial["html_body"],
            "purpose": initial.get("purpose", ""),
        }
        compose = reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})
        assert client.post(compose, data).status_code == 302
        row = OutboundEmail.objects.filter(team=team).order_by("pk").last()
        assert row.kind == (purpose or OutboundEmail.Kind.COMPOSE)
        assert row.types == [purpose or OutboundEmail.Kind.COMPOSE]
        assert MailTemplate.objects.get(pk=template.pk).purpose == purpose
