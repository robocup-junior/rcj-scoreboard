"""The page layout components of ``core/templatetags/ui.py`` and ``core/ui.py``."""

from django.template import Context, Template


def render(source, **context):
    return Template("{% load ui %}" + source).render(Context(context))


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
