"""scripts/backup.sh against stub pg_dump/psql binaries (no Postgres needed).

CI additionally round-trips a real dump through scripts/restore.sh.
"""

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

BACKUP_SH = Path(__file__).resolve().parent.parent / "scripts" / "backup.sh"
STAMP = "rcj_scoreboard-20260101T000000Z.dump"


@pytest.fixture
def stubs(tmp_path):
    """A bin dir whose pg_dump writes a marker (or fails), and whose psql answers a query."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pg_dump").write_text(
        '#!/bin/sh\n[ -n "$STUB_PG_DUMP_FAIL" ] && exit 1\n'
        'while [ $# -gt 0 ]; do [ "$1" = -f ] && echo dump > "$2"; shift; done\n'
    )
    (bin_dir / "psql").write_text('#!/bin/sh\necho "${STUB_PSQL_ANSWER:-f}"\n')
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    return bin_dir


def run(stubs, tmp_path, *args, **env):
    return subprocess.run(
        ["bash", str(BACKUP_SH), *args],
        env={
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "BACKUP_DIR": str(tmp_path / "backups"),
            "PGDATABASE": "rcj_scoreboard",
            **env,
        },
        capture_output=True,
        text=True,
    )


def dumps(tmp_path, kind):
    d = tmp_path / "backups" / kind
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


def seed(tmp_path, kind, count, month_step=False):
    d = tmp_path / "backups" / kind
    d.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        month, day = (i + 1, 1) if month_step else (1, i + 1)
        (d / f"rcj_scoreboard-2025{month:02d}{day:02d}T030000Z.dump").write_text("old")


def test_daily_run_writes_a_custom_format_dump_and_first_monthly(stubs, tmp_path):
    result = run(stubs, tmp_path, "run", "daily")
    assert result.returncode == 0, result.stderr
    [daily] = dumps(tmp_path, "daily")
    assert daily.startswith("rcj_scoreboard-") and daily.endswith(".dump")
    assert (tmp_path / "backups" / "daily" / daily).read_text() == "dump\n"
    # The first daily dump of a month is also kept as that month's monthly.
    assert dumps(tmp_path, "monthly") == [daily]


def test_daily_run_adds_no_second_monthly_in_the_same_month(stubs, tmp_path):
    monthly = tmp_path / "backups" / "monthly"
    monthly.mkdir(parents=True)
    existing = f"rcj_scoreboard-{datetime.now(UTC):%Y%m}01T000000Z.dump"
    (monthly / existing).write_text("old")
    assert run(stubs, tmp_path, "run", "daily").returncode == 0
    assert dumps(tmp_path, "monthly") == [existing]


def test_daily_retention_keeps_newest(stubs, tmp_path):
    seed(tmp_path, "daily", 31)
    assert run(stubs, tmp_path, "run", "daily", BACKUP_KEEP_DAILY="30").returncode == 0
    kept = dumps(tmp_path, "daily")
    assert len(kept) == 30
    # The two oldest seeded dumps went; today's dump sorts last and stays.
    assert "rcj_scoreboard-20250101T030000Z.dump" not in kept
    assert "rcj_scoreboard-20250102T030000Z.dump" not in kept
    assert kept[-1] > "rcj_scoreboard-2026"


def test_monthly_retention_keeps_newest(stubs, tmp_path):
    seed(tmp_path, "monthly", 12, month_step=True)
    assert run(stubs, tmp_path, "run", "daily", BACKUP_KEEP_MONTHLY="12").returncode == 0
    kept = dumps(tmp_path, "monthly")
    assert len(kept) == 12
    assert "rcj_scoreboard-20250101T030000Z.dump" not in kept


def test_hourly_run_uses_its_own_dir_and_retention(stubs, tmp_path):
    seed(tmp_path, "hourly", 5)
    assert run(stubs, tmp_path, "run", "hourly", BACKUP_KEEP_HOURLY="3").returncode == 0
    assert len(dumps(tmp_path, "hourly")) == 3
    assert dumps(tmp_path, "daily") == []
    assert dumps(tmp_path, "monthly") == []


def test_failed_dump_leaves_no_file_and_prunes_nothing(stubs, tmp_path):
    seed(tmp_path, "daily", 3)
    result = run(stubs, tmp_path, "run", "daily", BACKUP_KEEP_DAILY="1", STUB_PG_DUMP_FAIL="1")
    assert result.returncode != 0
    assert len(dumps(tmp_path, "daily")) == 3
    assert all(not name.endswith(".partial") for name in dumps(tmp_path, "daily"))


def test_run_clears_partials_left_by_a_killed_dump(stubs, tmp_path):
    seed(tmp_path, "daily", 0)
    stale = tmp_path / "backups" / "daily" / f"{STAMP}.partial"
    stale.write_text("half")
    assert run(stubs, tmp_path, "run", "daily").returncode == 0
    assert not stale.exists()


def test_unknown_kind_is_rejected(stubs, tmp_path):
    assert run(stubs, tmp_path, "run", "weekly").returncode != 0


def test_daily_run_archives_media_when_configured(stubs, tmp_path):
    media = tmp_path / "media"
    (media / "robots").mkdir(parents=True)
    (media / "robots" / "photo.jpg").write_bytes(b"jpeg")
    old = tmp_path / "backups" / "media"
    old.mkdir(parents=True)
    for i in range(3):
        (old / f"media-2025010{i + 1}T030000Z.tar").write_text("old")
    result = run(stubs, tmp_path, "run", "daily", MEDIA_DIR=str(media), BACKUP_KEEP_MEDIA="2")
    assert result.returncode == 0, result.stderr
    archives = dumps(tmp_path, "media")
    assert len(archives) == 2
    listing = subprocess.run(
        ["tar", "-tf", str(tmp_path / "backups" / "media" / archives[-1])],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "robots/photo.jpg" in listing


def test_hourly_run_skips_media(stubs, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    assert run(stubs, tmp_path, "run", "hourly", MEDIA_DIR=str(media)).returncode == 0
    assert dumps(tmp_path, "media") == []


@pytest.mark.parametrize(
    ("mode", "psql_answer", "expected"),
    [
        ("on", "f", 0),
        ("off", "t", 1),
        ("auto", "t", 0),
        ("auto", "f", 1),
    ],
)
def test_hourly_mode(stubs, tmp_path, mode, psql_answer, expected):
    result = run(
        stubs, tmp_path, "hourly-enabled", BACKUP_HOURLY=mode, STUB_PSQL_ANSWER=psql_answer
    )
    assert result.returncode == expected, result.stderr


def test_tick_at_nightly_hour_takes_a_daily(stubs, tmp_path):
    result = run(stubs, tmp_path, "tick", "03", BACKUP_NIGHTLY_HOUR="3", BACKUP_HOURLY="on")
    assert result.returncode == 0, result.stderr
    assert len(dumps(tmp_path, "daily")) == 1
    assert dumps(tmp_path, "hourly") == []


@pytest.mark.parametrize(("mode", "count"), [("on", 1), ("off", 0)])
def test_tick_off_hours_follows_hourly_mode(stubs, tmp_path, mode, count):
    result = run(stubs, tmp_path, "tick", "14", BACKUP_NIGHTLY_HOUR="3", BACKUP_HOURLY=mode)
    assert result.returncode == 0, result.stderr
    assert len(dumps(tmp_path, "hourly")) == count
    assert dumps(tmp_path, "daily") == []
