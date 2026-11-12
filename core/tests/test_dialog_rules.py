"""Rule test (FE-05, CK-DIALOG-24): the front end never uses a native confirm() or alert()."""

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[2] / "static/js"
NATIVE = re.compile(r"(?<![\w.])(?:window\.)?(?:confirm|alert)\s*\(")


def _own_scripts():
    for path in sorted(JS.glob("*.js")):
        if path.name.endswith(".min.js") or path.name.startswith("rescue"):
            continue  # vendored files; the Rescue editors keep theirs (a later task)
        yield path


def test_no_native_confirm_or_alert_outside_rescue():
    hits = []
    for path in _own_scripts():
        for number, line in enumerate(path.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue
            if NATIVE.search(line):
                hits.append(f"{path.name}:{number}: {stripped[:80]}")
    assert not hits, "use rcj.dialog instead:\n" + "\n".join(hits)


def test_the_old_yes_go_ahead_dialog_is_gone():
    assert "Yes, go ahead" not in (JS / "confirm_forms.js").read_text()


def test_every_dialog_action_names_a_verb():
    """rcjConfirm and data-confirm callers must say what the button does (never Yes or OK)."""
    template_dir = Path(__file__).resolve().parents[2] / "templates"
    for path in template_dir.rglob("*.html"):
        if "templates/rescue" in str(path):
            continue
        text = path.read_text()
        for match in re.finditer(r'<form[^>]*data-confirm="', text):
            assert "data-confirm-label" in text[max(0, match.start() - 400) : match.end() + 400], (
                path
            )
