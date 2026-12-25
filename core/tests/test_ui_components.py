"""The page layout components of ``core/templatetags/ui.py`` and ``core/web/ui.py``."""

import pytest
from django.template import Context, Template, TemplateSyntaxError


def render(source, **context):
    return Template("{% load ui %}" + source).render(Context(context))


@pytest.mark.sweep
def test_card_empty_escapes_its_text():
    html = render("{% card_empty text %}", text="<b>none</b>")
    assert 'class="panel-empty"' in html and "&lt;b&gt;none&lt;/b&gt;" in html


def test_card_rejects_unknown_arguments_and_stray_slots():
    with pytest.raises(TemplateSyntaxError):
        render('{% card title="T" colour="red" %}x{% endcard %}')
    with pytest.raises(TemplateSyntaxError):
        render("{% card_actions %}x{% endcard_actions %}")


def test_post_button_escapes_values_but_not_the_written_text():
    html = render(
        """{% post_button "&larr; {{ n }}" action="go" key=n confirm="Leave {{ n|default:'x' }}?" %}""",
        n='<"a">',
        csrf_token="tok",
    )
    value = "&lt;&quot;a&quot;&gt;"
    assert html == (
        f'<form method="post" class="d-inline" data-confirm="Leave {value}?"'
        f' data-confirm-label="&larr; {value}">'
        '<input type="hidden" name="csrfmiddlewaretoken" value="tok">'
        '<input type="hidden" name="action" value="go">'
        f'<input type="hidden" name="key" value="{value}">'
        f'<button type="submit" class="btn btn-sm btn-outline-secondary">&larr; {value}</button></form>'
    )


@pytest.mark.parametrize(
    "arguments", ["", '"Go" "core:shortlink_delete" 1 url="/x/"', '"Go" danger=False']
)
def test_post_button_refuses_arguments_it_cannot_follow(arguments):
    with pytest.raises(TemplateSyntaxError):
        render("{% post_button " + arguments + " %}")


def test_table_columns_attributes_and_escaping():
    html = render(
        '{% table end:"Points" hidden:"Actions" text:name label="Teams of {{ name }}" css="stack"'
        ' sortable="t-1" %}<tr></tr>{% endtable %}',
        name="<b>",
    )
    assert html == (
        '<div class="table-wrap"><table data-sortable class="table table-sm stack" id="t-1"'
        ' aria-label="Teams of &lt;b&gt;"><thead><tr><th scope="col" class="text-end">Points</th>'
        '<th scope="col"><span class="visually-hidden">Actions</span></th>'
        '<th scope="col" data-sort-type="text">&lt;b&gt;</th></tr></thead>'
        "<tbody><tr></tr></tbody></table></div>"
    )


def test_crumbs_link_every_label_but_the_page():
    html = render('{% crumbs "Runs" url "Run {{ n }}" %}', url="/r/?a=1&b=2", n="<1>")
    assert html == (
        '<span class="sep">/</span><a href="/r/?a=1&amp;b=2">Runs</a>'
        '<span class="sep">/</span><span class="cur">Run &lt;1&gt;</span>'
    )
    assert render("{% crumbs page_crumb %}") == ""
    with pytest.raises(TemplateSyntaxError):
        render('{% crumbs "Runs" url %}')
