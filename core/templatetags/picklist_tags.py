from django import template

from core.web.widgets import PickList

register = template.Library()


@register.simple_tag
def picklist(name, choices, selected=(), **options):
    """Render a pick list outside a form field.

    ``{% picklist "teams" groups selected=ids group="all" noun="teams" option_attrs=attrs id="x" %}``
    ``choices`` is as for :class:`core.web.widgets.PickList`; ``id`` becomes the wrapper id and the
    prefix of the checkbox ids.
    """
    attrs = {"id": options.pop("id")} if "id" in options else None
    return PickList(choices=choices, **options).render(name, list(selected), attrs)


@register.filter
def league_choices(leagues):
    """``leagues|league_choices``: ``(pk, "Soccer Entry (SE)")`` pairs for a pick list."""
    from core.web.picklists import league_options

    return league_options(leagues)


@register.filter
def pks(objects):
    """``objects|pks``: the primary keys of a list of model instances (``None`` -> empty)."""
    return [o.pk for o in objects or ()]
