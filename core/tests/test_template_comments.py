"""Static guard against multi-line ``{# ... #}`` template comments.

Django only strips the single-line ``{# ... #}`` form. A comment that
spans multiple lines is rendered verbatim into the response — which
just happened in `_sidebar.html` and `_match_edit_form_body.html`, and
leaked implementation notes into the user-visible HTML.

This test walks every ``templates/**/*.html`` file in the repo and
fails loudly if any ``{# ... #}`` span contains a newline. The fix is
always the same: replace with ``{% comment %} ... {% endcomment %}``.
"""

import pathlib
import re

_MULTI_LINE_HASH_COMMENT = re.compile(r"\{#(?:(?!#\}).)*?#\}", re.DOTALL)


def test_no_multiline_hash_comments():
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    templates = repo_root / "templates"
    offenders = []
    for path in templates.rglob("*.html"):
        source = path.read_text()
        for match in _MULTI_LINE_HASH_COMMENT.finditer(source):
            if "\n" in match.group(0):
                line = source[: match.start()].count("\n") + 1
                offenders.append(f"{path.relative_to(repo_root)}:{line}")
    assert not offenders, (
        "Multi-line {# ... #} template comments leak into rendered HTML. "
        "Replace with {% comment %}...{% endcomment %}.\nOffenders:\n  " + "\n  ".join(offenders)
    )
