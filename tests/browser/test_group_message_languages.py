"""The translations on the "Send a message" screen."""

import pytest

from core.tests.factories import MailTemplateFactory

pytestmark = [pytest.mark.browser, pytest.mark.django_db(transaction=True)]

SET = """([name, text]) => {
  const box = document.querySelector(`[name="${name}"]`);
  box.value = text;
  if (box._quill) box._quill.clipboard.dangerouslyPasteHTML(text);
}"""
TEXT = 'name => document.querySelector(`[name="${name}"]`).value'


def test_picking_a_template_clears_the_translations_of_the_replaced_text(
    host_page, live_server, smoke
):
    page, tournament = host_page, smoke.tournament
    tournament.other_languages = ["de"]
    tournament.save()
    template = MailTemplateFactory(
        tournament=tournament, name="Zeta", subject="Zeta", html_body="<p>Zeta</p>", purpose=""
    )
    page.goto(f"{live_server.url}/t/{tournament.slug}/mail/")
    page.wait_for_function("document.querySelector('[name=tr_de_html_body]')._quill")
    page.evaluate(SET, ["tr_de_subject", "Alt"])
    page.evaluate(SET, ["tr_de_html_body", "<p>Alt</p>"])
    assert "Alt" in page.evaluate(TEXT, "tr_de_html_body")

    page.evaluate(
        f"document.querySelector('#template-pick input[value=\"{template.pk}\"]').click()"
    )
    assert page.evaluate(TEXT, "subject") == "Zeta"
    assert page.evaluate(TEXT, "tr_de_subject") == ""
    assert "Alt" not in page.evaluate(TEXT, "tr_de_html_body")
