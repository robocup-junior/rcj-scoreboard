"""Regression tests for the rich-text sanitizer (core/richtext.py) used
by Mail compose/templates (``sanitize_host_html``) and Rescue Document
Submission answers (``sanitize_answer_html``). Every test exercises a
real payload -- allowed markup that must survive, or a concrete attack
vector that must not -- never a bare "it ran without raising" check.

Pure functions, no DB: plain pytest functions, no ``pytestmark``.
"""

from html.parser import HTMLParser

import pytest

from core.richtext import sanitize_answer_html, sanitize_host_html

_IMAGE_KEY = "A" * 43


# ---------------------------------------------------------------------------
# 1. Tag allowlist
# ---------------------------------------------------------------------------

_SEMANTIC_TAGS_HTML = (
    "<h1>H1</h1><h2>H2</h2><h3>H3</h3><h4>H4</h4><h5>H5</h5><h6>H6</h6>"
    "<strong>bold</strong><em>italic</em><u>under</u><s>strike</s>"
    "<sub>sub</sub><sup>sup</sup>"
    "<blockquote>quote</blockquote>"
    "<ol><li>item</li></ol>"
    "<p>para</p>Line1<br>Line2"
    '<a href="https://example.com">link</a>'
)


@pytest.mark.parametrize(
    "src",
    [
        "https://x.com/a.png",  # external host (tracking pixel / hotlink)
        "http://x.com/a.png",
        "//x.com" + "/t/cup/rescue/document-images/" + _IMAGE_KEY + "/",  # protocol-relative
        "https://x.com/t/cup/rescue/document-images/" + _IMAGE_KEY + "/",  # own path, other host
        "/media/rescue-documents/1/team/2/q/inline/a.png",  # raw storage path
        "/t/cup/rescue/document-images/" + _IMAGE_KEY + "/?track=1",
        "/t/cup/rescue/cabinet/",  # own site, different route
        "data:image/png;base64,iVBORw0KGgo=",
    ],
)
def test_answer_img_src_not_pointing_at_own_image_route_is_dropped(src):
    out = sanitize_answer_html(f'<img src="{src}" width="20">')
    assert "src=" not in out
    assert 'width="20"' in out


# ---------------------------------------------------------------------------
# 2. Class allowlist -- validated by value, not merely by attribute name
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 3. data-list allowlist -- validated by value
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. Inline style value restriction (color / background-color only, and
#    only a plain hex/rgb() value per declaration -- checked inside bleach
#    by the span attribute callable, then run through a real CSS parser).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. Core XSS vectors -- must be neutralized by BOTH sanitizers.
# ---------------------------------------------------------------------------


def test_onerror_attribute_does_not_survive():
    payload = '<img src=x onerror="alert(1)">'
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "onerror" not in out


class _AttrCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.attrs = []

    def handle_starttag(self, tag, attrs):
        self.attrs += [(tag, name) for name, _ in attrs]

    handle_startendtag = handle_starttag


def _dangerous_attrs(html):
    parser = _AttrCollector()
    parser.feed(html)
    parser.close()
    return [
        (tag, name)
        for tag, name in parser.attrs
        if name.startswith("on") or name in ("autofocus", "tabindex")
    ]


@pytest.mark.parametrize(
    "payload",
    [
        # The reviewer's payload, and variants of it: a `style=` at the end
        # of an attribute value used to be rewritten by a regex over
        # bleach's output, breaking its quoting.
        '<a href="http://e/style=">q"" autofocus tabindex=0 onfocus=alert(document.domain) x="</a>',
        '<a href="https://e/" title="style=">q"" autofocus onfocus=alert(1) x="</a>',
        '<a href="mailto:a@b.c?style=">q"" tabindex=1 onclick=alert(1) x="</a>',
        '<p><a href="https://e/style=">q</a>"" onmouseover=alert(1) x="</p>',
        '<span style="color:#fff" class="ql-ui">style="</span>" onmouseover=alert(1) x="',
        '<a title=">" href="https://e/">q" onfocus=alert(1) autofocus x="</a>',
    ],
)
def test_sanitized_output_never_parses_to_event_handler_attributes(payload):
    for sanitize in (sanitize_answer_html, sanitize_host_html):
        out = sanitize(payload)
        assert _dangerous_attrs(out) == [], (sanitize.__name__, out)
        # Re-sanitizing the stored value (the next save) must stay safe too.
        assert _dangerous_attrs(sanitize(out)) == [], (sanitize.__name__, out)


# ---------------------------------------------------------------------------
# 6. Link safety forcing -- every surviving <a> gets rel/target added.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 7. Protocol allowlist -- only http/https/mailto hrefs survive.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. Round-trip fidelity -- sanitizing already-sanitized content is a
#    no-op, never lossy on repeated saves.
# ---------------------------------------------------------------------------


def test_sanitize_answer_html_is_idempotent():
    combo = (
        '<p class="ql-align-center"><strong>Bold</strong> and '
        '<span style="color: rgb(230, 0, 0)">red</span> text</p>'
        '<ol><li data-list="bullet">One</li><li data-list="bullet">Two</li></ol>'
        '<a href="https://example.com">link</a>'
    )
    first_pass = sanitize_answer_html(combo)
    second_pass = sanitize_answer_html(first_pass)
    assert first_pass == second_pass
    # Sanity: the first pass actually kept the interesting content, so the
    # idempotency check isn't trivially true over an empty string.
    assert "Bold" in first_pass and "red" in first_pass and "One" in first_pass


# ---------------------------------------------------------------------------
# 9. Empty / None / whitespace-only input.
# ---------------------------------------------------------------------------
