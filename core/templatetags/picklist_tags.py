from django import template

from core.web.widgets import PickList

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
    # A single list starts empty unless the template passes the value to tick.
    options.setdefault("start_empty", True)
    value = (selected or None) if options.get("single") else list(selected)
    return PickList(choices=choices, **options).render(name, value, attrs)


@register.filter
def league_choices(leagues):
    """``leagues|league_choices``: ``(pk, "Soccer Entry (SE)")`` pairs for a pick list."""
    from core.web.picklists import league_options

    return league_options(leagues)


@register.filter
def league_abbrev_choices(leagues):
    """``leagues|league_abbrev_choices``: ``(abbrev, "Soccer Entry (SE)")`` pairs for a pick list."""
    from core.web.picklists import league_value_options

    return league_value_options(leagues)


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
