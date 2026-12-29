"""Plain-text alternative derived from HTML mail bodies (core/mail/html_text.py)."""

from core.mail.html_text import html_to_text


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


def test_html_to_text_empty():
    assert html_to_text("") == ""


def test_html_to_text_nested_links_keep_both_texts():
    html = '<a href="https://a.test">x <a href="https://b.test">y</a> z</a>'
    assert html_to_text(html) == "x [1] y [2] z\n\n[1] https://a.test\n[2] https://b.test"
