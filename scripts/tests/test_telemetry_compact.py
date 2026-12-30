"""`telemetry.py compact`: the dry-run report changes nothing; `--apply` refuses below the
free-disk floor, while a `telemetry.py sync` process is alive, or when the projected
post-compact free space would fall below the floor, then prunes, VACUUMs into a verified
copy and swaps it in, keeping the original as a `.bak`. The refusal fixtures trigger exactly
their own guard: the floor one passes a floor no disk can satisfy, the sync one keeps a real
process alive whose command line matches the pgrep pattern, so the liveness check itself
fires. The apply-path tests stub `sync_processes_alive` and pass `floor_gb=0` — a machine's
stray syncs and disk headroom must not decide them; the default floor is pinned by the
report test."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lib import config_root
from lib.telemetry import allowlist, compact, emit, importer, store

REAL_SCRIPTS = Path(__file__).resolve().parent.parent

# A gate payload is five identifiers (lib/telemetry/allowlist.py). Each is written at the
# allowlist's limit, so a fixture row is large and carries no member an export would refuse.
WIDE = "w" * allowlist.IDENT_LIMIT


def _event(kind: str, days_old: float, session: str = "compact") -> dict:
    when = datetime.now(timezone.utc) - timedelta(days=days_old)
    stamp = when.isoformat(timespec="microseconds")
    return {"event_id": emit.uuid7(), "session_id": session, "kind": kind,
            "source_key": "test:compact", "provenance": "live", "time": stamp,
            "fields": {"session": WIDE, "verb": WIDE, "gate": WIDE, "outcome": WIDE, "time": stamp,
                       "source_key": WIDE}}


def _seed(counts: "dict[str, tuple[int, int]]") -> None:
    """Rows per kind: (past the retention window, kept by it)."""
    for kind, (old, new) in counts.items():
        rows = ([_event(kind, 20) for _ in range(old)]) + ([_event(kind, 5) for _ in range(new)])
        assert store.insert_rows("events", rows)["failed"] == 0


def _record() -> Path:
    return config_root.telemetry_db()


def _bytes(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def _digest(path: Path) -> "str | None":
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _quick_check(path: Path) -> str:
    conn = store.open_record_readonly(path, timeout_s=30.0)
    try:
        return conn.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        conn.close()


def _compact_cli(env, *flags: str):
    return subprocess.run([sys.executable, str(REAL_SCRIPTS / "telemetry.py"), "compact", *flags],
                          capture_output=True, text=True, timeout=120, check=False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv(importer.PRUNE_RUNS_ENV, str(tmp_path / "runs" / "telemetry-prune.runs.jsonl"))
    return tmp_path


def _runs_lines(tmp_path) -> list:
    path = tmp_path / "runs" / "telemetry-prune.runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _no_side_files(record: Path, allow_bak: bool = False) -> None:
    """Nothing beside the record except the known side files: its WAL pair, its origin side
    file, the compact lock — and, after a successful apply, the kept .bak."""
    suffixes = (".lock", "-wal", "-shm", ".origin")
    leftovers = [p.name for p in record.parent.iterdir()
                 if p != record and not p.name.endswith(suffixes)
                 and not (allow_bak and ".bak-" in p.name)]
    assert leftovers == [], leftovers


# --- the dry run ---------------------------------------------------------------------------------

def test_dry_run_reports_sizes_counts_and_verdict_without_touching_anything(env):
    _seed({"gate": (2, 3)})
    record = _record()
    before_main, before_wal = _digest(record), _digest(record.with_name(record.name + "-wal"))
    proc = _compact_cli(env)
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["exists"] and report["floor_bytes"] == int(compact.FLOOR_GB * 2 ** 30)
    assert report["kinds"]["gate"]["rows"] == 5
    assert report["kinds"]["gate"]["expired_rows"] == 2
    assert report["rows"] == 5 and report["expired_rows"] == 2
    assert 0 < report["projected_bytes"] < report["bytes"]
    # The default-floor verdict is the machine's call (its free disk decides) — check the
    # decision against this snapshot, self-consistent against the report's own figures; a
    # floor the fixture always satisfies pins the compact verdict without reading the machine.
    if report["free_bytes"] < report["floor_bytes"]:
        assert report["verdict"] == "refuse: free space below the floor"
    elif report["projected_free_bytes"] < report["floor_bytes"]:
        assert report["verdict"] == "refuse: projected post-compact free space below the floor"
    else:
        assert report["verdict"] == "compact"
    proc_ok = _compact_cli(env, "--floor-gb", "0")
    assert proc_ok.returncode == 0, proc_ok.stderr
    report_ok = json.loads(proc_ok.stdout)
    assert report_ok["floor_bytes"] == 0 and report_ok["verdict"] == "compact"
    assert report["bytes"] == _bytes(record) + _bytes(record.with_name(record.name + "-wal"))
    assert _digest(record) == before_main
    # The read-only open may leave a zero-byte -wal/-shm pair beside the record; the report
    # writes through neither. Whatever existed before must be byte-identical or empty.
    wal_now = _digest(record.with_name(record.name + "-wal"))
    assert wal_now == before_wal or _bytes(record.with_name(record.name + "-wal")) == 0
    assert _runs_lines(env) == []
    assert _quick_check(record) == "ok"
    conn = store.open_readonly()
    try:
        assert len(conn.execute("SELECT event_id FROM events").fetchall()) == 5
    finally:
        conn.close()
    _no_side_files(record)


def test_dry_run_verdict_names_the_floor_it_would_refuse_at(env):
    _seed({"gate": (1, 1)})
    proc = _compact_cli(env, "--floor-gb", str(10 ** 9))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["verdict"].startswith("refuse:")


# --- the guards ----------------------------------------------------------------------------------

def test_apply_refuses_below_floor_with_a_named_message(env):
    _seed({"gate": (1, 1)})
    record = _record()
    before = _digest(record)
    proc = _compact_cli(env, "--apply", "--floor-gb", str(10 ** 9))
    assert proc.returncode == 2
    assert "below the" in proc.stderr and "floor" in proc.stderr
    assert "the original record is unchanged" in proc.stderr
    assert _digest(record) == before
    _no_side_files(record)


def test_apply_refuses_while_sync_alive(env):
    """The fixture fakes the *process*, not the store lock: a real live command line matching
    the telemetry.py sync invocation, so the pgrep refusal itself fires."""
    _seed({"gate": (1, 1)})
    record = _record()
    fake = env / "scripts"
    fake.mkdir()
    (fake / "telemetry.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    sleeper = subprocess.Popen([sys.executable, str(fake / "telemetry.py"), "sync", "--session", "fixture"])
    try:
        assert sleeper.poll() is None
        before = _digest(record)
        proc = _compact_cli(env, "--apply", "--floor-gb", "0")
        assert proc.returncode == 2
        assert "telemetry.py sync process is alive" in proc.stderr
        assert "the original record is unchanged" in proc.stderr
        assert _digest(record) == before
    finally:
        sleeper.kill()
        sleeper.wait()
    _no_side_files(record)


def test_a_missing_pgrep_fails_closed(env, monkeypatch):
    _seed({"gate": (1, 1)})
    monkeypatch.setattr(compact, "_pgrep", lambda: None)
    with pytest.raises(compact.CompactRefused, match="pgrep unavailable"):
        compact.apply(floor_gb=0.0)


# --- the apply -----------------------------------------------------------------------------------

@pytest.fixture
def quiet_syncs(monkeypatch):
    """No machine stray may decide the apply-path tests: stub the liveness check."""
    monkeypatch.setattr(compact, "sync_processes_alive", lambda: [])


def test_apply_shrinks_the_record_keeps_a_bak_and_records_the_run(env, quiet_syncs):
    _seed({"gate": (60, 60)})
    record = _record()
    result = compact.apply(floor_gb=0.0)
    assert result["applied"] and result["bytes_after"] < result["bytes_before"]
    assert result["bytes_after"] == _bytes(record)
    bak = Path(result["bak"])
    assert bak.exists() and bak.stat().st_mode & 0o777 == 0o600
    conn = store.open_readonly()
    try:
        remaining = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        conn.close()
    assert remaining == 60
    assert _quick_check(record) == "ok"
    lines = _runs_lines(env)
    assert len(lines) == 1 and lines[0]["removed_by_kind"] == {"gate": 60}
    _no_side_files(record, allow_bak=True)


def test_a_mid_apply_failure_leaves_the_original_valid(env, quiet_syncs):
    _seed({"gate": (30, 30)})
    record = _record()
    result = compact.apply(floor_gb=0.0)        # a first good apply leaves exactly one .bak
    stale_bak = Path(result["bak"])
    stale_digest = _digest(stale_bak)
    conn = store.open_readonly()
    try:
        kept_ids = {row[0] for row in conn.execute("SELECT event_id FROM events")}
    finally:
        conn.close()
    os.chmod(record.parent, 0o500)             # the compacted copy cannot be created mid-apply
    try:
        with pytest.raises(compact.CompactRefused, match="the original record is unchanged"):
            compact.apply(floor_gb=0.0)
    finally:
        os.chmod(record.parent, 0o700)
    assert _quick_check(record) == "ok"
    conn = store.open_readonly()
    try:
        assert {row[0] for row in conn.execute("SELECT event_id FROM events")} == kept_ids
    finally:
        conn.close()
    assert _digest(stale_bak) == stale_digest
    assert len(_runs_lines(env)) == 1          # the failed apply added no completed-looking run line
    _no_side_files(record, allow_bak=True)


def test_a_rerun_sweeps_only_baks_older_than_a_week(env, quiet_syncs):
    _seed({"gate": (5, 5)})
    record = _record()
    first = compact.apply(floor_gb=0.0)
    fresh_bak = Path(first["bak"])
    old_bak = record.with_name(record.name + ".bak-20200101T000000Z")
    old_bak.write_bytes(b"stale")
    old_mtime = (datetime.now() - timedelta(days=compact.BAK_KEEP_DAYS + 1)).timestamp()
    os.utime(old_bak, (old_mtime, old_mtime))
    time.sleep(1.1)                            # the second .bak stamp differs from the first
    compact.apply(floor_gb=0.0)
    assert not old_bak.exists() and fresh_bak.exists()


def test_verify_refuses_a_copy_whose_row_counts_differ(env, quiet_syncs):
    """The apply's verify gate is load-bearing on its own: a copy that lost rows is refused,
    not swapped in."""
    _seed({"gate": (1, 1)})
    result = compact.apply(floor_gb=0.0)       # the .bak is a self-contained copy of the record
    bak = Path(result["bak"])
    conn = sqlite3.connect(str(bak))
    try:
        conn.execute("DELETE FROM events")
        conn.commit()
    finally:
        conn.close()
    expected = {"events": 1}                  # what the live record still holds
    with pytest.raises(compact.CompactRefused, match="the original record is unchanged"):
        compact._verify_compacted(bak, expected)
