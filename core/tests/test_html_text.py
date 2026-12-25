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


@pytest.mark.sweep
def test_html_to_text_numbers_links_and_reuses_the_number_of_a_repeated_address():
    html = (
        '<p><a href="https://a.test">Rules</a>, <a href="${portal_url}">your portal</a>'
        ' and the <a href="https://a.test">rules</a> again.</p>'
    )
    assert html_to_text(html) == (
        "Rules [1], your portal [2] and the rules [1] again.\n\n"
        "[1] https://a.test\n[2] ${portal_url}"
    )


def test_html_to_text_bare_url_and_script_are_not_duplicated():
    html = '<p><a href="https://x.test">https://x.test</a></p><script>alert(1)</script><p>&amp; done</p>'
    assert html_to_text(html) == "https://x.test\n\n& done"


def test_html_to_text_empty():
    assert html_to_text("") == ""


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


def test_html_to_text_nested_links_keep_both_texts():
    html = '<a href="https://a.test">x <a href="https://b.test">y</a> z</a>'
    assert html_to_text(html) == "x [1] y [2] z\n\n[1] https://a.test\n[2] https://b.test"


@pytest.mark.sweep
def test_html_to_text_li_and_br_inside_a_link_keep_text_and_url():
    html = '<a href="https://a.test"><li>one</li>t<br>u</a>'
    text = html_to_text(html)
    assert "one" in text and "t" in text and "u" in text
    assert text.endswith("u [1]\n\n[1] https://a.test")


@pytest.mark.sweep
def test_html_to_text_fragment_links_show_only_the_text():
    assert html_to_text('<p><a href="#top">Back to top</a></p>') == "Back to top"


@pytest.mark.sweep
def test_html_to_text_mailto_links_show_the_address_once():
    assert html_to_text('<a href="mailto:a@b.test">a@b.test</a>') == "a@b.test"
    assert html_to_text('<a href="mailto:a@b.test">mail me</a>') == (
        "mail me [1]\n\n[1] mailto:a@b.test"
    )
