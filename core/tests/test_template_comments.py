import pathlib
import re

_HASH_COMMENT = re.compile(r"\{#(?:(?!#\}).)*?#\}", re.DOTALL)


def test_no_multiline_hash_comments():
    """Django renders a ``{# #}`` spanning lines verbatim; use ``{% comment %}`` instead."""
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    offenders = []
    for path in (repo_root / "templates").rglob("*.html"):
        source = path.read_text()
        for found in _HASH_COMMENT.finditer(source):
            if "\n" in found.group(0):
                line = source[: found.start()].count("\n") + 1
                offenders.append(f"{path.relative_to(repo_root)}:{line}")
    assert not offenders
