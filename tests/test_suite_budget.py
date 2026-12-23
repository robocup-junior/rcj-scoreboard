"""scripts/suite-budget.sh: warns over 4 minutes on the reference PC, and never fails."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "suite-budget.sh"


@pytest.mark.skipif(os.name == "nt", reason="on Windows a bare bash starts WSL")
@pytest.mark.parametrize(
    "args, summary, warns",
    [
        (["pytest", "rcjserver"], "== 9 passed in 270.00s (0:04:30) ==", True),  # 248 s
        (["pytest", "rcjserver"], "== 9 passed in 255.00s (0:04:15) ==", False),  # 235 s
        (["browser", "nightly"], "1 failed, 8 passed in 241.00s", True),
        (["pytest", "nightly"], "Interrupted before any summary", False),
        (["pytest", "laptop"], "== 9 passed in 999.00s ==", False),
    ],
)
def test_warns_only_over_budget_and_never_fails(tmp_path, args, summary, warns):
    (tmp_path / "log").write_text(f"collected\n{summary}\n", newline="\n")
    # Relative paths and cwd, so no path reaches bash that it might read differently.
    shutil.copy(SCRIPT, tmp_path / "budget.sh")
    run = subprocess.run(
        ["bash", "budget.sh", *args, "log"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert ("over the 240 s budget" in run.stdout) is warns
    assert ("docs/TESTING.md" in run.stdout) is warns
