"""Server-side sanitization for rich-text HTML entered through
``static/js/rich_text_editor.js`` (vendored Quill 2.x -- see that file's
docstring). The allowlist below is not guessed: it was built from the
*actual* ``quill.root.innerHTML`` output for every toolbar format,
captured by driving a real Quill instance in a browser (bold/italic/
underline/strike/blockquote/code-block/headers/lists/sub-superscript/
indent/direction/size/color/background/font/align/link/image -- the
full toolbar, see ``static/js/rich_text_editor.js``'s ``TEXT_TOOLBAR``).
Notable, non-obvious things that capture revealed:

- Bold/italic/underline/strike render as ``<strong>``/``<em>``/``<u>``/
  ``<s>`` (not ``<b>``/``<i>``).
- Lists, indent, direction, size, font, and align are **CSS-class
  driven**, not semantic markup or inline styles: e.g. a bullet list is
  ``<ol><li data-list="bullet">`` (Quill's own live-DOM rendering always
  wraps in ``<ol>`` regardless of list type; ``quill.snow.css``'s
  ``.ql-editor`` * scoped rules use the ``data-list`` value + CSS
  counters/pseudo-elements to actually draw a bullet vs. a number vs. a
  checkbox), and indent/direction/size/font/align are ``ql-*`` classes.
  Any HTML consumer of a sanitized value therefore MUST render inside a
  ``.ql-editor``-classed container with ``quill.snow.min.css`` loaded, or
  these formats silently lose their visual appearance (structurally
  harmless, but ugly) -- see ``templates/rescue/document_portal.html``'s
  read-only branch.
- Code blocks render as nested ``<div class="ql-code-block-container">``
  / ``<div class="ql-code-block">``, not ``<pre>``/``<code>``.
- Color/background genuinely are inline ``style`` (the one format Quill
  does not express as a class) -- restricted below to a `color:#rrggbb`
  / `background-color:#rrggbb` pattern only, never a raw passthrough.
- Mail HTML is sent to real inboxes, which do not load
  ``quill.snow.css``: list/indent/size/font/align formatting may not
  render in all email clients (no external stylesheet support). Bold/
  italic/underline/strike/headers/blockquote/links render everywhere
  (plain semantic tags, no CSS dependency). This is a known, accepted
  limitation, not a bug -- WYSIWYG-to-email-safe-HTML normally requires
  a separate CSS-inlining pass, out of scope here.

Client-side restrictions on which toolbar buttons exist are NOT a
security boundary: any caller can bypass the UI entirely and POST
arbitrary HTML directly. Every rich-text field MUST be sanitized here,
server-side, before it is stored -- never sanitized only on render, so
every stored value is trusted for ``|safe`` template rendering.

Two allowlist tiers, matching the two current call sites' trust levels:

- :func:`sanitize_host_html` -- Mail compose/template bodies. Authored
  by a tournament HOST (already a privileged role gated by
  ``HostRequiredMixin`` -- the source Mail feature already let hosts
  hand-type raw HTML into a plain textarea with zero sanitization, so
  this does not lower the existing trust boundary, it only tidies
  output the rich editor itself cannot avoid producing, e.g. stray
  attributes from a paste). No ``image`` support (see
  ``static/js/rich_text_editor.js``'s docstring for why: the source's
  own Mail Quill instance had an image *button* with no real upload
  handler, falling through to inlining an unbounded base64 blob --
  not a feature worth parity with).
- :func:`sanitize_answer_html` -- Rescue Document Submission free-text
  answers. Authored by a competition TEAM through a bearer-token portal
  (no account, effectively anonymous) and later re-displayed to hosts and
  reviewers -- a stored-XSS path if unsanitized. Includes ``img``, but the
  team posts the raw HTML, so ``src`` is whatever the client sent: it is
  kept only when it is a relative path resolving to the
  ``rescue:document_answer_image`` capability route (what
  ``rescue.documents.RescueDocumentAnswerImageUploadView`` returns), so a
  submitted answer can never hotlink an external host (tracking pixels,
  content swapped after review, mixed content). External links forced to
  ``rel="noopener noreferrer nofollow" target="_blank"`` so a submitted
  link can never window.open-hijack a host's tab.
"""

import re
from urllib.parse import urlsplit

import bleach
from bleach.css_sanitizer import CSSSanitizer
from django.urls import Resolver404, get_script_prefix, resolve

_COMMON_TAGS = [
    "p",
    "br",
    "strong",
    "em",
    "u",
    "s",
    "sub",
    "sup",
    "blockquote",
    "ol",
    "li",
    "div",
    "span",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
]

# `class`/`data-list` are validated by value below (_ALLOWED_CLASS_RE /
# _ALLOWED_DATA_LIST), not merely allowed as bare attribute names --
# bleach's tag->[names] form can't restrict *values*, so every tag that
# carries one uses the tag->callable form instead.
_HOST_ALLOWED_TAGS = [*_COMMON_TAGS, "a"]
_ANSWER_ALLOWED_TAGS = [*_COMMON_TAGS, "a", "img"]

_ALLOWED_CLASS_RE = re.compile(
    r"^ql-("
    r"indent-[1-8]"
    r"|direction-rtl"
    r"|align-(center|right|justify)"
    r"|size-(small|large|huge)"
    r"|font-(serif|monospace)"
    r"|code-block-container|code-block"
    r"|ui"
    r")$"
)
_ALLOWED_DATA_LIST = {"ordered", "bullet", "checked", "unchecked"}
# Quill's color/background formats are the one thing it expresses as an
# inline `style` rather than a class. bleach zeroes out any `style`
# value unless a real CSS parser validates it (silently -- allowing the
# attribute *name* alone is not enough), hence the ``tinycss2`` /
# ``CSSSanitizer`` dependency below rather than a hand-rolled regex --
# a real parser correctly rejects multi-declaration/`background:url(...)`
# shorthand smuggling that a regex would need to reinvent. CSSSanitizer
# only allowlists the *property name* though, not its value shape --
# `color: expression(alert(1))` (the old IE `expression()` vector; dead
# in every modern engine, but cheap to close) sails through property-
# name filtering alone, so _strip_unsafe_style_values below is a second,
# value-level pass restricting the two allowed properties to a plain
# rgb()/hex color, run *after* bleach.clean.
_CSS_SANITIZER = CSSSanitizer(allowed_css_properties=["color", "background-color"])
_SAFE_STYLE_VALUE_RE = re.compile(
    r"^(color|background-color):\s*"
    r"(#[0-9a-fA-F]{3,6}|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\))\s*;?\s*$"
)


def _classes_ok(tag, name, value):
    return name == "class" and all(_ALLOWED_CLASS_RE.match(cls) for cls in value.split())


def _data_list_ok(tag, name, value):
    return name == "data-list" and value in _ALLOWED_DATA_LIST


def _strip_unsafe_style_values(html: str) -> str:
    def _clean_style(match):
        decls = [d.strip() for d in match.group(1).split(";") if d.strip()]
        safe = [d for d in decls if _SAFE_STYLE_VALUE_RE.match(d + ";")]
        return f'style="{"; ".join(safe)}"' if safe else ""

    return re.sub(r'style="([^"]*)"', _clean_style, html)


_HOST_ALLOWED_ATTRS = {
    "p": _classes_ok,
    "div": _classes_ok,
    "li": _data_list_ok,
    "span": lambda tag, name, value: _classes_ok(tag, name, value) or name == "style",
    "a": ["href", "title"],
}


#: The one URL name an answer ``<img src>`` may point at -- see the module
#: docstring. Resolved, not prefix-matched, so ``..``/encoded tricks that
#: land anywhere else are rejected.
ANSWER_IMAGE_URL_NAME = "rescue:document_answer_image"


def _is_answer_image_src(value: str) -> bool:
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        return False
    path = parts.path
    prefix = get_script_prefix()
    if not path.startswith(prefix):
        return False
    try:
        match = resolve("/" + path[len(prefix) :])
    except Resolver404:
        return False
    return match.view_name == ANSWER_IMAGE_URL_NAME


def _answer_img_attr_ok(tag, name, value):
    if name in ("width", "height"):
        return True
    return name == "src" and _is_answer_image_src(value)


_ANSWER_ALLOWED_ATTRS = {
    **_HOST_ALLOWED_ATTRS,
    "a": ["href"],
    "img": _answer_img_attr_ok,
}

_SAFE_PROTOCOLS = ["http", "https", "mailto"]


def _force_link_safety(html: str) -> str:
    """Force every surviving ``<a>`` to open safely in a new tab --
    bleach's tag/attribute allowlist alone does not add attributes, only
    strips disallowed ones."""

    def _add_rel_target(match):
        tag = match.group(0)
        if "target=" not in tag:
            tag = tag[:-1] + ' target="_blank"' + tag[-1:]
        if "rel=" not in tag:
            tag = tag[:-1] + ' rel="noopener noreferrer nofollow"' + tag[-1:]
        return tag

    return re.sub(r"<a\b[^>]*>", _add_rel_target, html)


def sanitize_host_html(raw: str) -> str:
    """Sanitize a host-authored rich-text field (Mail compose/template
    body). See module docstring for the trust-level rationale."""
    cleaned = bleach.clean(
        raw or "",
        tags=_HOST_ALLOWED_TAGS,
        attributes=_HOST_ALLOWED_ATTRS,
        protocols=_SAFE_PROTOCOLS,
        css_sanitizer=_CSS_SANITIZER,
        strip=True,
    )
    cleaned = _strip_unsafe_style_values(cleaned)
    return _force_link_safety(cleaned)


def sanitize_answer_html(raw: str) -> str:
    """Sanitize a team-authored rich-text document-submission answer.
    See module docstring for the stored-XSS rationale."""
    cleaned = bleach.clean(
        raw or "",
        tags=_ANSWER_ALLOWED_TAGS,
        attributes=_ANSWER_ALLOWED_ATTRS,
        protocols=_SAFE_PROTOCOLS,
        css_sanitizer=_CSS_SANITIZER,
        strip=True,
    )
    cleaned = _strip_unsafe_style_values(cleaned)
    return _force_link_safety(cleaned)
