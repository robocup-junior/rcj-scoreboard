"""Fail when a hand-written source file is longer than 1,000 lines.

Long files are hard to find your way around (docs/ARCHITECTURE.md). A file that
has a real reason to stay long belongs in ``EXCEPTIONS``, with that reason; the
check fails when a listed file no longer needs its entry.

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
        lines = len(path.read_text().splitlines())
        if lines > LIMIT:
            problems.append(f"{rel}: {lines} lines (over {LIMIT}); split it")
    stale = [
        rel
        for rel in EXCEPTIONS
        if rel not in tracked or len((root / rel).read_text().splitlines()) <= LIMIT
    ]
    problems += [f"{rel}: no longer over the limit; remove it from EXCEPTIONS" for rel in stale]
    print("\n".join(problems) or f"every source file is within {LIMIT} lines or listed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
