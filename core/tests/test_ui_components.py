"""The page layout components of ``core/templatetags/ui.py`` and ``core/web/ui.py``."""

import pytest
from django.template import Context, Template, TemplateSyntaxError
from django.test import RequestFactory

from core.web.ui import tab_items

SPEC = (("one", "One", "tournament:dashboard"), ("two", "Two", "tournament:dashboard"))


def render(source, **context):
    return Template("{% load ui %}" + source).render(Context(context))


@pytest.mark.sweep
def test_card_renders_title_count_pills_actions_and_body():
    html = render(
        '{% card title="Hand-ins" subtitle="RL" count=3 id="hand" %}'
        '{% card_pills %}<span class="pill ok">Set up</span>{% endcard_pills %}'
        "{% card_actions %}<button>Go</button>{% endcard_actions %}"
        "<p>Body</p>{% endcard %}"
    )
    assert 'class="panel card-block"' in html and "<details" not in html
    assert 'id="hand"' in html and 'id="hand-title"' in html
    assert "Hand-ins" in html and "RL" in html and ">3<" in html
    assert '<span class="pill ok">Set up</span>' in html
    assert '<div class="card-actions"><button>Go</button></div>' in html
    assert html.count("<p>Body</p>") == 1  # the slots are not rendered in the body twice
    assert "panel-body" in html


@pytest.mark.sweep
def test_card_slots_work_inside_if_and_are_optional():
    html = render(
        '{% card title="T" %}{% if show %}{% card_actions %}<b>A</b>{% endcard_actions %}{% endif %}x{% endcard %}',
        show=False,
    )
    assert "card-actions" not in html and ">x<" in html.replace("\n", "")
    shown = render(
        '{% card title="T" %}{% if show %}{% card_actions %}<b>A</b>{% endcard_actions %}{% endif %}x{% endcard %}',
        show=True,
    )
    assert "<b>A</b>" in shown


@pytest.mark.sweep
def test_collapsible_card_is_details_open_unless_collapsed():
    open_card = render('{% card title="T" collapsible=True %}x{% endcard %}')
    assert '<details class="panel card-block"' in open_card
    assert "<summary" in open_card and " open" in open_card.split(">")[0]
    closed = render('{% card title="T" collapsible=True collapsed=True %}x{% endcard %}')
    assert "<details" in closed and " open" not in closed.split(">")[0]


@pytest.mark.sweep
def test_collapsible_actions_sit_outside_the_summary():
    html = render(
        '{% card title="T" collapsible=True %}{% card_actions %}<b>A</b>{% endcard_actions %}x{% endcard %}'
    )
    assert html.index("</summary>") < html.index("<b>A</b>")


@pytest.mark.sweep
def test_flush_card_has_no_body_padding_and_zero_count_shows():
    padded = render('{% card title="T" count=0 %}x{% endcard %}')
    assert 'class="card-body panel-body"' in padded and ">0<" in padded
    assert 'class="card-body"' in render('{% card title="T" flush=True %}x{% endcard %}')


@pytest.mark.sweep
def test_nested_cards_keep_their_own_slots():
    html = render(
        '{% card title="Outer" %}{% card_pills %}O{% endcard_pills %}'
        '{% card title="Inner" %}{% card_pills %}I{% endcard_pills %}{% endcard %}{% endcard %}'
    )
    assert html.count('class="card-pills"') == 2


@pytest.mark.sweep
def test_card_empty_escapes_its_text():
    html = render("{% card_empty text %}", text="<b>none</b>")
    assert 'class="panel-empty"' in html and "&lt;b&gt;none&lt;/b&gt;" in html


def test_card_rejects_unknown_arguments_and_stray_slots():
    with pytest.raises(TemplateSyntaxError):
        render('{% card title="T" colour="red" %}x{% endcard %}')
    with pytest.raises(TemplateSyntaxError):
        render("{% card_actions %}x{% endcard_actions %}")


@pytest.mark.sweep
def test_page_tabs_modes():
    tabs = [
        {"key": "a", "label": "A", "url": "/a/", "active": True},
        {"key": "b", "label": "B", "url": "/b/", "active": False},
    ]
    pages = render('{% page_tabs tabs label="Docs" %}', tabs=tabs)
    assert 'data-tabs="pages"' in pages and 'aria-label="Docs"' in pages
    assert 'aria-current="page"' in pages and "data-tab=" not in pages
    panels = render('{% page_tabs tabs label="Ed" mode="panels" %}', tabs=tabs)
    assert 'data-tabs="panels"' in panels and 'data-tab="b"' in panels


@pytest.mark.sweep
@pytest.mark.django_db
def test_tab_items_builds_urls_and_keeps_parameters():
    request = RequestFactory().get("/", {"sport": "soccer", "other": "x"})
    items = tab_items(request, SPEC, "two", keep=("sport",), slug="demo")
    assert [i["key"] for i in items] == ["one", "two"]
    assert [i["active"] for i in items] == [False, True]
    assert all(i["url"].endswith("/?sport=soccer") for i in items)
    plain = tab_items(RequestFactory().get("/"), SPEC, "one", slug="demo")
    assert "?" not in plain[0]["url"]
