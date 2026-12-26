"""The page layout components of ``core/templatetags/ui.py`` and ``core/web/ui.py``."""

import pytest
from django.template import Context, Template, TemplateSyntaxError

SPEC = (("one", "One", "tournament:dashboard"), ("two", "Two", "tournament:dashboard"))


def render(source, **context):
    return Template("{% load ui %}" + source).render(Context(context))


def test_card_rejects_unknown_arguments_and_stray_slots():
    with pytest.raises(TemplateSyntaxError):
        render('{% card title="T" colour="red" %}x{% endcard %}')
    with pytest.raises(TemplateSyntaxError):
        render("{% card_actions %}x{% endcard_actions %}")
