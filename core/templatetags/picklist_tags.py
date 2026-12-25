from django import template
from django.utils.html import format_html

from core.web.widgets import PickList, PickOne

register = template.Library()


@register.simple_tag
def picklist(name, choices, selected=(), **options):
    """Render a pick list outside a form field.

    ``{% picklist "teams" groups selected=ids group="all" noun="teams" option_attrs=attrs id="x" %}``
    ``choices`` is as for :class:`core.web.widgets.PickList`; ``id`` becomes the wrapper id and the
    prefix of the checkbox ids. With ``single=True`` ``selected`` is the one value (or blank); a
    single list with no ``selected`` has nothing ticked.
    """
    attrs = {"id": options.pop("id")} if "id" in options else None
    if options.pop("single", False):
        widget = PickOne(choices=choices, **{"start_empty": True} | options)
        return widget.render(name, selected or None, attrs)
    return PickList(choices=choices, **options).render(name, list(selected), attrs)


@register.simple_tag
def filter_pick(label, name, choices, popover="", **options):
    """A pick list with its label in a filter bar (``_saved_filter_bar.html``):
    ``{% filter_pick "Status" "status" choices selected=status single=True id="f-status" %}``.
    ``popover`` names its button when that is not the label; the rest is as for ``picklist``."""
    field = picklist(name, choices, popover=popover or label, label=label, **options)
    return format_html('<div><span class="fbar-label">{}</span>{}</div>', label, field)


@register.inclusion_tag("components/filter_input.html", takes_context=True)
def filter_input(context, label, name, value, id, placeholder="", type="search"):
    """A typed filter (``type``: ``search`` or ``date``) with its label in a filter bar:
    ``{% filter_input "Team" "q" q id="f-q" placeholder="Search teams" %}``. A link with
    ``?focus=<name>`` opens the page with the cursor in it."""
    request = context.get("request")
    return {
        "label": label,
        "name": name,
        "value": value or "",
        "id": id,
        "placeholder": placeholder,
        "type": type,
        "autofocus": request is not None and request.GET.get("focus") == name,
    }


@register.filter
def league_choices(leagues):
    """``leagues|league_choices``: ``(pk, "Soccer Entry (SE)")`` pairs for a pick list."""
    from core.web.picklists import league_options

    return league_options(leagues)


@register.filter
def pks(objects):
    """``objects|pks``: the primary keys of a list of model instances (``None`` -> empty)."""
    return [o.pk for o in objects or ()]


@register.filter
def tick_choices(ticks):
    """``ticks|tick_choices``: ``(key, label)`` pairs of ``RoleTick`` rows for a pick list."""
    return [(tick.key, tick.label) for tick in ticks]


@register.filter
def ticked(ticks):
    """``ticks|ticked``: the keys of the checked ``RoleTick`` rows."""
    return [tick.key for tick in ticks if tick.checked]
