"""Fail when a hand-written source file is longer than 1,000 lines.

Long files are hard to find your way around (docs/ARCHITECTURE.md). A file that
has a real reason to stay long belongs in ``EXCEPTIONS``, with that reason. A
file still waiting to be split belongs in ``TO_SPLIT``, with its length when it
was listed; it may shrink, not grow. The check fails when a listed file no
longer needs its entry.

    uv run python scripts/check_file_size.py
"""

import re
import subprocess
import sys
from pathlib import Path

LIMIT = 1000
CHECKED = re.compile(r"\.(py|html|js|css)$")
SKIPPED = re.compile(r"(^|/)(migrations|vendor)/|\.min\.")

# path -> why it may stay over the limit
EXCEPTIONS: dict[str, str] = {
    "static/js/calendar_app.js": (
        "one closure whose sections share state reassigned at run time (D, G, LW, PXM, the"
        " indexes); a split means rewriting every reference through a shared object, not"
        " moving code, and several tests slice the file by text markers"
    ),
}

# path -> its length when it was listed; it may shrink, not grow
TO_SPLIT: dict[str, int] = {
    "core/people/service.py": 1194,
    "core/tests/access_matrix_declarations.py": 1001,
    "core/tests/test_applications.py": 1415,
    "core/tests/test_people_views.py": 1664,
    "core/views/people.py": 1492,
}


def _lines(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    problems = []
    for rel in tracked:
        if not CHECKED.search(rel) or SKIPPED.search(rel) or rel in EXCEPTIONS:
            continue
        path = root / rel
        if not path.is_file():
            continue
        lines = _lines(path)
        cap = TO_SPLIT.get(rel, LIMIT)
        if lines > cap:
            what = f"grew past its recorded {cap}" if rel in TO_SPLIT else f"over {LIMIT}"
            problems.append(f"{rel}: {lines} lines ({what}); split it")
    for listed, name in ((EXCEPTIONS, "EXCEPTIONS"), (TO_SPLIT, "TO_SPLIT")):
        problems += [
            f"{rel}: no longer over the limit; remove it from {name}"
            for rel in listed
            if rel not in tracked or _lines(root / rel) <= LIMIT
        ]
    print("\n".join(problems) or f"every source file is within {LIMIT} lines or listed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
