"""Page layout components: ``{% page_tabs %}``, ``{% card %}``, ``{% card_empty %}``,
``{% publish_pill %}``, ``{% publish_words %}`` and ``{% post_button %}``.

Usage and examples: docs/DESIGN.md, "Page layout components".
"""

import re

from django import template
from django.template.base import render_value_in_context
from django.template.defaulttags import CsrfTokenNode, URLNode
from django.template.exceptions import TemplateSyntaxError
from django.template.loader import render_to_string
from django.utils.html import format_html, json_script
from django.utils.safestring import mark_safe

register = template.Library()

_SLOTS = "ui_card_slots"
_SLOT_NAMES = ("pills", "actions")


@register.inclusion_tag("components/tabs.html")
def page_tabs(tabs, label="Sections", mode="pages"):
    """The tab bar. ``tabs``: items of ``core.web.ui.tab_items``. ``mode="pages"``: every tab is a
    page (``tab_swap.js`` swaps it in place); ``mode="panels"``: every tab shows one panel of the
    same page (``editor_tabs.js``)."""
    return {"tabs": tabs, "label": label, "mode": mode}


@register.inclusion_tag("components/publish_pill.html")
def publish_pill(state, title=""):
    """The publish state of a match or calendar item as a pill: "Not published", "Published" or
    "Published, changed since". ``state``: ``publish_state`` of either (``draft``/``internal``,
    ``published``, ``changed``); ``title``: an optional tooltip."""
    from core.publish.state import label, tone

    return {"state": state, "label": label(state), "tone": tone(state), "title": title}


@register.simple_tag
def publish_words():
    """The publish state words for a script (``#publish-words``: ``{"draft": "Not published",
    "published": …, "changed": …}``), so JavaScript shows the pill's words without copying them."""
    from core.publish.state import STATE_LABELS

    return json_script(STATE_LABELS, "publish-words")


class _SlotNode(template.Node):
    """``{% card_pills %}`` / ``{% card_actions %}``: hands its content to the enclosing card."""

    def __init__(self, name, nodelist):
        self.name = name
        self.nodelist = nodelist

    def render(self, context):
        slots = context.render_context.get(_SLOTS)
        if slots is None:
            raise TemplateSyntaxError(f"card_{self.name} is only allowed inside {{% card %}}")
        slots[self.name] = slots.get(self.name, "") + self.nodelist.render(context)
        return ""


def _slot_tag(name):
    def compile_slot(parser, token):
        nodelist = parser.parse((f"endcard_{name}",))
        parser.delete_first_token()
        return _SlotNode(name, nodelist)

    register.tag(f"card_{name}", compile_slot)


for _name in _SLOT_NAMES:
    _slot_tag(_name)


class _CardNode(template.Node):
    def __init__(self, nodelist, options):
        self.nodelist = nodelist
        self.options = options

    def render(self, context):
        options = {key: value.resolve(context) for key, value in self.options.items()}
        render_context = context.render_context
        outer = render_context.get(_SLOTS)
        slots = render_context[_SLOTS] = {}
        try:
            body = self.nodelist.render(context)  # the slots fill `slots` while the body renders
        finally:
            render_context[_SLOTS] = outer
        return render_to_string(
            "components/card.html",
            {
                "title": options.get("title", ""),
                "subtitle": options.get("subtitle", ""),
                "count": options.get("count"),
                "id": options.get("id", ""),
                "collapsible": bool(options.get("collapsible", False)),
                "collapsed": bool(options.get("collapsed", False)),
                "remember": bool(options.get("remember", False)) and bool(options.get("id")),
                "flush": bool(options.get("flush", False)),
                "muted": bool(options.get("muted", False)),
                "heading": options.get("heading") if options.get("heading") in (2, 3, 4) else "",
                "pills": mark_safe(slots.get("pills", "")),
                "actions": mark_safe(slots.get("actions", "")),
                "body": body,
            },
        )


_CARD_OPTIONS = (
    "title",
    "subtitle",
    "count",
    "id",
    "collapsible",
    "collapsed",
    "remember",
    "flush",
    "muted",
    "heading",
)


@register.tag
def card(parser, token):
    """``{% card title=… subtitle=… count=… id=… collapsible=False collapsed=False remember=False
    flush=False muted=False %}…{% endcard %}``; ``{% card_pills %}`` and ``{% card_actions %}`` blocks inside
    fill the header (anywhere in the body, also inside ``{% if %}``)."""
    bits = token.split_contents()[1:]
    options = {}
    for bit in bits:
        key, sep, value = bit.partition("=")
        if not sep or key not in _CARD_OPTIONS:
            raise TemplateSyntaxError(f"card: unknown or malformed argument {bit!r}")
        options[key] = parser.compile_filter(value)
    nodelist = parser.parse(("endcard",))
    parser.delete_first_token()
    return _CardNode(nodelist, options)


@register.simple_tag
def card_empty(text):
    """The empty state inside a card."""
    return format_html('<div class="panel-empty">{}</div>', text)


class _Text:
    """One argument as escaped HTML: an expression, or a quoted text with ``{{ … }}`` in it."""

    _QUOTED = re.compile(r"""(["'])(?:(?!\1).)*\1""")
    _SLOT = re.compile(r"\{\{\s*(.+?)\s*\}\}")

    def __init__(self, parser, source):
        quoted = self._QUOTED.fullmatch(source)
        parts = self._SLOT.split(source[1:-1]) if quoted else ["", source, ""]
        self.words = parts[::2]
        self.values = [parser.compile_filter(value) for value in parts[1::2]] + [None]

    def render(self, context):
        return "".join(
            word + (render_value_in_context(value.resolve(context), context) if value else "")
            for word, value in zip(self.words, self.values, strict=True)
        )


_KEYWORD = re.compile(r"([\w-]+)=(.+)")
_POST_BUTTON_FLAGS = ("danger", "toolbar")
_POST_BUTTON_OPTIONS = (
    *_POST_BUTTON_FLAGS,
    "url",
    "css",
    "form_css",
    "confirm",
    "confirm_label",
    "aria_label",
    "send",
)


class _PostButtonNode(template.Node):
    def __init__(self, options, fields):
        self.options = options
        self.fields = fields

    def render(self, context):
        options = {key: value.render(context) for key, value in self.options.items()}
        label = options["label"]
        danger, toolbar = "danger" in options, "toolbar" in options
        css = "btn btn-sm btn-outline-danger" if danger else "btn btn-sm btn-outline-secondary"
        if toolbar:
            css = "btn btn-outline-secondary btn-field"
        confirm = options.get("confirm")
        asks = confirm is not None
        send_name, _, send_value = options.get("send", "").partition("=")
        form = _attributes(
            ("action", options.get("url")),
            ("class", options.get("form_css", "d-inline") or None),
            ("aria-label", label if toolbar else None),
            ("data-confirm", confirm),
            ("data-confirm-label", options.get("confirm_label", label) if asks else None),
        )
        button = _attributes(
            ("class", options.get("css", css)),
            ("name", send_name or None),
            ("value", send_value if send_name else None),
            ("aria-label", options.get("aria_label")),
        )
        hidden = "".join(
            f'<input type="hidden" name="{name}" value="{value.render(context)}">'
            for name, value in self.fields.items()
        )
        return mark_safe(
            f'<form method="post"{form}{" data-confirm-danger" if asks and danger else ""}>'
            f"{CsrfTokenNode().render(context)}{hidden}"
            f'<button type="submit"{button}>{label}</button></form>'
        )


def _attributes(*pairs):
    return "".join(f' {name}="{value}"' for name, value in pairs if value is not None)


@register.tag
def post_button(parser, token):
    """``{% post_button "Delete" "app:route" arg … field=value … %}``: a form that posts one button.

    Texts may hold ``{{ … }}``: ``confirm="Delete {{ team.name }}?"``. A route takes its arguments
    in the order of its path; ``url=`` is an address worked out elsewhere; neither posts to the
    page itself. Every keyword that is not an option (``_POST_BUTTON_OPTIONS``) is a hidden input.

    ``confirm``: the question asked first, ``confirm_label`` its button (else the label).
    ``danger=True``: a red button and question. ``toolbar=True``: stands in a filter bar.
    ``send="name=value"``: what the button itself posts. ``css``, ``form_css``: other classes."""
    positional, options, fields = [], {}, {}
    for bit in token.split_contents()[1:]:
        keyword = _KEYWORD.fullmatch(bit)
        if not keyword:
            positional.append(bit)
        elif keyword[1] in _POST_BUTTON_FLAGS and keyword[2] != "True":
            raise TemplateSyntaxError(f"post_button: write {keyword[1]}=True or leave it out")
        else:
            group = options if keyword[1] in _POST_BUTTON_OPTIONS else fields
            group[keyword[1]] = _Text(parser, keyword[2])
    if not positional or (len(positional) > 1 and "url" in options):
        raise TemplateSyntaxError("post_button takes a label, then a route or url=, not both")
    options["label"] = _Text(parser, positional[0])
    if len(positional) > 1:
        route, *args = map(parser.compile_filter, positional[1:])
        options["url"] = URLNode(route, args, {}, None)
    return _PostButtonNode(options, fields)
