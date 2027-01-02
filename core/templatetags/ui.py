"""Page layout components: ``{% page_tabs %}``, ``{% card %}``, ``{% card_empty %}``,
``{% publish_pill %}`` and ``{% publish_words %}``.

Usage and examples: docs/DESIGN.md, "Page layout components".
"""

from django import template
from django.template.defaultfilters import filesizeformat
from django.template.exceptions import TemplateSyntaxError
from django.template.loader import render_to_string
from django.utils.html import format_html, json_script
from django.utils.safestring import mark_safe
from django.utils.translation import gettext, pgettext

register = template.Library()


@register.filter
def file_size(size):
    """``filesizeformat`` with the decimal separator of the page's language ("1,5 MB"). Our own
    ``formats`` keep the English one, because numbers in forms and scripts rely on it."""
    return filesizeformat(size).replace(".", pgettext("decimal separator", "."))


_SLOTS = "ui_card_slots"
_SLOT_NAMES = ("pills", "actions")


@register.inclusion_tag("components/tabs.html")
def page_tabs(tabs, label="", mode="pages"):
    """The tab bar. ``tabs``: items of ``core.web.ui.tab_items``. ``mode="pages"``: every tab is a
    page (``tab_swap.js`` swaps it in place); ``mode="panels"``: every tab shows one panel of the
    same page (``editor_tabs.js``)."""
    return {"tabs": tabs, "label": label or gettext("Sections"), "mode": mode}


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

    words = {state: gettext(word) for state, word in STATE_LABELS.items()}
    return json_script(words, "publish-words")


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
