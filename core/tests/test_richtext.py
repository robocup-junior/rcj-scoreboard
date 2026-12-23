"""Regression tests for the rich-text sanitizer (core/richtext.py) used
by Mail compose/templates (``sanitize_host_html``) and Rescue Document
Submission answers (``sanitize_answer_html``). Every test exercises a
real payload -- allowed markup that must survive, or a concrete attack
vector that must not -- never a bare "it ran without raising" check.

Pure functions, no DB: plain pytest functions, no ``pytestmark``.
"""

from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.richtext import sanitize_answer_html, sanitize_host_html

_IMAGE_KEY = "A" * 43


def _own_image_src(slug="cup", key=_IMAGE_KEY):
    return reverse("documents:answer_image", kwargs={"slug": slug, "key": key})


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


@pytest.mark.sweep
def test_semantic_tags_survive_sanitize_answer_html():
    out = sanitize_answer_html(_SEMANTIC_TAGS_HTML)
    for tag in ("h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "u", "s", "sub", "sup"):
        assert f"<{tag}>" in out and f"</{tag}>" in out
    assert "<blockquote>" in out
    assert "<ol>" in out and "<li>" in out
    assert "<p>" in out
    assert "<br>" in out
    assert '<a href="https://example.com"' in out


@pytest.mark.sweep
def test_semantic_tags_survive_sanitize_host_html():
    out = sanitize_host_html(_SEMANTIC_TAGS_HTML)
    for tag in ("h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "u", "s", "sub", "sup"):
        assert f"<{tag}>" in out and f"</{tag}>" in out
    assert "<blockquote>" in out
    assert "<ol>" in out and "<li>" in out
    assert "<p>" in out
    assert "<br>" in out
    assert '<a href="https://example.com"' in out


@pytest.mark.sweep
def test_own_answer_image_survives_for_answer_html_only():
    payload = f'<img src="{_own_image_src()}" width="20" height="10">'
    assert sanitize_answer_html(payload) == payload
    # Mail has no image support at all: the whole element disappears.
    assert sanitize_host_html(payload) == ""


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


@pytest.mark.sweep
def test_allowed_ql_classes_survive_by_value():
    for cls in (
        "ql-indent-3",
        "ql-align-center",
        "ql-size-huge",
        "ql-font-serif",
        "ql-code-block-container",
    ):
        out = sanitize_answer_html(f'<div class="{cls}">x</div>')
        assert f'class="{cls}"' in out, f"{cls} should have survived: {out!r}"


@pytest.mark.sweep
def test_disallowed_class_values_are_dropped_tag_survives():
    out = sanitize_answer_html('<div class="evil-xyz">x</div>')
    assert "class=" not in out
    assert out == "<div>x</div>"

    # ql-indent-N is only valid for N in 1-8.
    out_oob = sanitize_answer_html('<div class="ql-indent-99">x</div>')
    assert "class=" not in out_oob
    assert out_oob == "<div>x</div>"


# ---------------------------------------------------------------------------
# 3. data-list allowlist -- validated by value
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_allowed_data_list_values_survive():
    for value in ("ordered", "bullet", "checked", "unchecked"):
        out = sanitize_answer_html(f'<li data-list="{value}">x</li>')
        assert f'data-list="{value}"' in out


@pytest.mark.sweep
def test_data_list_attribute_injection_attempt_is_dropped():
    out = sanitize_answer_html("""<li data-list="'; alert(1)">x</li>""")
    assert "data-list=" not in out
    assert "alert(1)" not in out
    assert out == "<li>x</li>"


# ---------------------------------------------------------------------------
# 4. Inline style value restriction (color / background-color only, and
#    only a plain hex/rgb() value per declaration -- checked inside bleach
#    by the span attribute callable, then run through a real CSS parser).
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_safe_color_style_values_survive():
    for style in ("color: rgb(230, 0, 0)", "color:#ff0000"):
        out = sanitize_answer_html(f'<span style="{style}">x</span>')
        assert style in out or style.replace(" ", "") in out.replace(" ", "")
        assert "style=" in out


@pytest.mark.sweep
def test_unsafe_style_values_are_stripped():
    for style in (
        "color: expression(alert(1))",
        "background:url(javascript:alert(1))",
        "background-image: url(evil.com/x.png)",
    ):
        out = sanitize_answer_html(f'<span style="{style}">x</span>')
        assert "expression(" not in out
        assert "url(" not in out
        assert "javascript:" not in out


@pytest.mark.sweep
def test_quill_color_and_background_declarations_survive_together():
    style = "color: rgb(230, 0, 0); background-color: rgb(0, 102, 204);"
    for out in (
        sanitize_answer_html(f'<span style="{style}">x</span>'),
        sanitize_host_html(f'<span style="{style}">x</span>'),
    ):
        assert f'style="{style}"' in out


@pytest.mark.sweep
def test_style_with_one_unsafe_declaration_is_dropped_entirely():
    out = sanitize_answer_html('<span style="color:#f00; background:url(x)">x</span>')
    assert out == "<span>x</span>"


# ---------------------------------------------------------------------------
# 5. Core XSS vectors -- must be neutralized by BOTH sanitizers.
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_script_tag_is_stripped():
    payload = "<script>alert(1)</script>"
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "<script" not in out
        assert "</script>" not in out


def test_onerror_attribute_does_not_survive():
    payload = '<img src=x onerror="alert(1)">'
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "onerror" not in out


@pytest.mark.sweep
def test_javascript_protocol_link_is_neutralized():
    payload = '<a href="javascript:alert(1)">x</a>'
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "javascript:" not in out


@pytest.mark.sweep
def test_svg_onload_is_fully_stripped():
    payload = "<svg onload=alert(1)>"
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "<svg" not in out
        assert "onload" not in out


@pytest.mark.sweep
def test_iframe_is_fully_stripped():
    payload = '<iframe src="evil.com"></iframe>'
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "<iframe" not in out
        assert "evil.com" not in out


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


@pytest.mark.sweep
def test_surviving_links_get_rel_and_target_forced():
    payload = '<a href="https://example.com">text</a>'
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert 'rel="noopener noreferrer nofollow"' in out
        assert 'target="_blank"' in out


@pytest.mark.sweep
@pytest.mark.parametrize(
    "payload",
    [
        '<a href="https://e.com/?target=x&amp;rel=y">text</a>',
        '<a href="https://e.com" target="_self" rel="opener">text</a>',
    ],
)
def test_rel_and_target_are_forced_whatever_the_link_carries(payload):
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert out.count('target="_blank"') == 1
        assert out.count('rel="noopener noreferrer nofollow"') == 1
        assert "_self" not in out and '"opener"' not in out


# ---------------------------------------------------------------------------
# 7. Protocol allowlist -- only http/https/mailto hrefs survive.
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_disallowed_protocol_href_is_stripped():
    payload = '<a href="ftp://evil.com">x</a>'
    for out in (sanitize_answer_html(payload), sanitize_host_html(payload)):
        assert "ftp://evil.com" not in out
        assert "href=" not in out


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


@pytest.mark.sweep
def test_sanitize_host_html_is_idempotent():
    combo = (
        '<p class="ql-align-center"><strong>Bold</strong> and '
        '<span style="color: rgb(230, 0, 0)">red</span> text</p>'
        '<a href="https://example.com">link</a>'
    )
    first_pass = sanitize_host_html(combo)
    second_pass = sanitize_host_html(first_pass)
    assert first_pass == second_pass
    assert "Bold" in first_pass and "red" in first_pass


# ---------------------------------------------------------------------------
# 9. Empty / None / whitespace-only input.
# ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_empty_and_none_input_returns_empty_string():
    assert sanitize_answer_html("") == ""
    assert sanitize_answer_html(None) == ""
    assert sanitize_host_html("") == ""
    assert sanitize_host_html(None) == ""


@pytest.mark.sweep
def test_whitespace_only_input_carries_no_markup_or_executable_content():
    # Whitespace-only text has nothing for bleach to strip, so it is
    # passed through unchanged -- but it must never grow tags/scripts,
    # and stripping it yields nothing of substance.
    for raw in ("   ", "\t\n  \n"):
        answer_out = sanitize_answer_html(raw)
        host_out = sanitize_host_html(raw)
        assert answer_out.strip() == ""
        assert host_out.strip() == ""
        assert "<" not in answer_out and "<" not in host_out
