"""Plain-text alternative derived from HTML mail bodies (core/mail/html_text.py)."""

import pytest
from django.core import mail

from core.mail.html_text import html_to_text
from core.models import OutboundEmail


def test_html_to_text_keeps_links_paragraphs_and_breaks():
    html = (
        '<p>Hi ${team_name},</p><p>See <a href="https://x.test/a?b=1&amp;c=2">the portal</a>.'
        "</p><p>line<br>break</p><ul><li>one</li><li>two</li></ul>"
    )
    assert html_to_text(html) == (
        "Hi ${team_name},\n\nSee the portal [1].\n\nline\nbreak\n\n- one\n- two"
        "\n\n[1] https://x.test/a?b=1&c=2"
    )


def test_html_to_text_bare_url_and_script_are_not_duplicated():
    html = '<p><a href="https://x.test">https://x.test</a></p><script>alert(1)</script><p>&amp; done</p>'
    assert html_to_text(html) == "https://x.test\n\n& done"


@pytest.mark.sweep
def test_send_outbound_email_derives_text_when_row_has_no_plain_body(tournament):
    from core.mail.sending import send_outbound_email

    row = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="x@example.test",
        subject="S",
        html_body='<p>Read <a href="https://r.test">here</a></p>',
        plain_body="",
        tracking_token="tok-html-text",
    )
    send_outbound_email(row)
    assert mail.outbox[-1].body == "Read here [1]\n\n[1] https://r.test"
