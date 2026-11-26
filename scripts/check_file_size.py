"""Fail when a hand-written source file is longer than 1,000 lines.

Long files are hard to find your way around (docs/ARCHITECTURE.md). The files in
``TO_SPLIT`` were over the limit when the check was added: each may not grow past
the size recorded here, and its line goes away when the file is split. A file that
has a real reason to stay long belongs in ``EXCEPTIONS``, with that reason.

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
EXCEPTIONS: dict[str, str] = {}

# path -> its length when the check was added; it may shrink, not grow
TO_SPLIT = {
    "core/activity/page.py": 1029,
    "core/audience.py": 1206,
    "core/forms/tournament.py": 1402,
    "core/mail/views.py": 1201,
    "core/models.py": 1662,
    "core/people/service.py": 1194,
    "core/team_events/service.py": 1948,
    "core/tests/test_access_matrix.py": 1853,
    "core/tests/test_applications.py": 1415,
    "core/tests/test_archive_lock.py": 1046,
    "core/tests/test_autoplace_views.py": 1049,
    "core/tests/test_people_views.py": 1664,
    "core/tests/test_referee_import_parser.py": 1257,
    "core/tests/test_referee_import_views.py": 1391,
    "core/views/people.py": 1511,
    "core/views/team_event.py": 1095,
    "documents/models.py": 1176,
    "rescue/tests/test_views.py": 1448,
    "rescue/views.py": 1280,
    "soccer/schedule_changes.py": 1038,
    "soccer/scheduling.py": 1514,
    "soccer/tests/test_autoplace.py": 1310,
    "soccer/tests/test_calendar_moves.py": 1050,
    "soccer/tests/test_match_results_entry.py": 1011,
    "soccer/tests/test_schedule_changes.py": 1330,
    "static/css/rcj-theme.css": 3071,
    "static/js/calendar_app.js": 1974,
    "static/js/rescue_map_editor.js": 1784,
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
        lines = len(path.read_text(encoding="utf-8").splitlines())
        cap = TO_SPLIT.get(rel, LIMIT)
        if lines > cap:
            what = f"grew past its recorded {cap}" if rel in TO_SPLIT else f"over {LIMIT}"
            problems.append(f"{rel}: {lines} lines ({what}); split it")
    stale = [rel for rel in TO_SPLIT if rel not in tracked]
    stale += [
        rel
        for rel in TO_SPLIT
        if rel in tracked and len((root / rel).read_text(encoding="utf-8").splitlines()) <= LIMIT
    ]
    problems += [f"{rel}: no longer over the limit; remove it from TO_SPLIT" for rel in stale]
    print("\n".join(problems) or f"every source file is within {LIMIT} lines or listed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
