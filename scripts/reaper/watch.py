"""The disk watch: at most one alert a day while free space stays below the pressure threshold,
and an alert at once on a sharp fall or a critical remainder.

Difficulty removed: the pressure pass recorded its readings locally and nobody read them, so a
lasting shortage reached the machine's owner only by accident, and a day is too long to wait
when space is going fast. The watch rides the same pass, dates the shortage from its log, and
sends through the notifier seam with the four facts the owner needs to act on: how low and how
long, what the cleanup already removed, what is largest, and what only a hand can free. Inert
until the ``disk-watch`` key is true in the reaper opt-in.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from mandate_cycle import notifiers
from reaper import opt_in

OPT_IN_KEY = "disk-watch"
DAY = 24 * 3600.0
HOUR = 3600.0
CRITICAL = 2.0
MINUTE = 60.0
REPORT_RUN_GAP = 2 * 3600.0
TOP = 3


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _epoch(value: object) -> "float | None":
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).timestamp()
        except ValueError:
            return None
    return None


def _read_state(path: Path) -> dict:
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _write_state(path: Path, state: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def note_failure(state_path: Path, exc: BaseException) -> None:
    """Record a watch failure as ``last_error``; never raises, so a full disk is not worsened."""
    try:
        state = _read_state(state_path)
        state["last_error"] = f"{type(exc).__name__}: {exc}"
        _write_state(state_path, state)
    except OSError:
        pass


def deliver_now(pressure_log: Path):
    """The delivery the runner hands the watch: the real notifier seam, digests beside the log."""
    digests_dir = Path(pressure_log).parent / "watch-digests"

    def _deliver(text: str, *, cycle_id: str) -> notifiers.Delivery:
        return notifiers.deliver(text, digests_dir=digests_dir, cycle_id=cycle_id)

    return _deliver


def _window(
    pressure_log: Path, now: float, threshold_bytes: "int | None" = None,
) -> "list[tuple[float, float, float]] | None":
    """Last day's readings under the same policy. Untagged historical rows are percentages."""
    try:
        lines = Path(pressure_log).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    unit = "bytes" if threshold_bytes is not None else "percent"
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
            if row.get("threshold_unit", "percent") != unit:
                continue
            if threshold_bytes is not None and row["threshold"] != threshold_bytes:
                continue
            ts = _epoch(row["ts"])
            free = min(row["free"].values())
            threshold = float(row["threshold"])
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if ts is not None and now - DAY <= ts <= now:
            rows.append((ts, float(free), threshold))
    return rows


def _date_shortage(window: "list[tuple[float, float, float]] | None", state: dict, now: float) -> float:
    """The oldest below row of the window later than the state's last at-or-above time; with no
    such time, later than the window's newest at-or-above row (the barrier — a row at or above
    its threshold ends the stretch of every row before it); with no barrier every below row
    qualifies; with no qualifying row, now."""
    last_above = _epoch(state.get("last_at_or_above"))
    below = [(ts, free) for ts, free, threshold in (window or []) if free < threshold]
    if last_above is not None:
        qualifying = [ts for ts, _ in below if ts > last_above]
    else:
        # Rows the pressure pass writes are always below their threshold, so this barrier is defensive.
        barrier = max(
            (ts for ts, free, threshold in (window or []) if free >= threshold), default=None)
        qualifying = [ts for ts, _ in below if barrier is None or ts > barrier]
    return min(qualifying) if qualifying else now


def _cleanup_part(removal_log: Path, now: float) -> str:
    """What the automatic cleanup removed in the last 24 h, per reaper, from outcome rows."""
    try:
        lines = Path(removal_log).read_text(encoding="utf-8").splitlines()
    except OSError:
        return "cleanup: removal log unavailable, removed count unknown"
    counts: dict[str, int] = {}
    for line in lines:
        try:
            row = json.loads(line)
            ts = _epoch(row["ts"])
            reaper = str(row["reaper"])
        except (KeyError, TypeError, ValueError):
            continue
        if ts is None or row.get("outcome") != "removed" or not now - DAY <= ts <= now:
            continue
        counts[reaper] = counts.get(reaper, 0) + 1
    if not counts:
        return "cleanup: the automatic cleanup removed nothing in the last 24 h"
    joined = ", ".join(f"{name} removed {count}" for name, count in sorted(counts.items()))
    return f"cleanup: removed in the last 24 h: {joined}"


def _report_parts(body: str) -> "tuple[str, int]":
    """Split ``<date>[-n]`` where the ISO date itself carries hyphens: only a numeric tail
    after a full YYYY-MM-DD counts as the sequence number."""
    date, sep, tail = body.rpartition("-")
    if sep and tail.isdigit() and len(date) == 10 and date.count("-") == 2:
        return date, int(tail)
    return body, 1


def _report_sort_key(name: str) -> tuple:
    return _report_parts(name[len("disk-usage-"):-len(".json")])


def _newest_report(report_dir: Path) -> "tuple[Path, str] | None":
    """The newest ``disk-usage-<date>[-n].json`` of the directory, judged on its filename."""
    try:
        names = [p.name for p in Path(report_dir).iterdir()
                 if p.name.startswith("disk-usage-") and p.name.endswith(".json")]
    except OSError:
        return None
    if not names:
        return None
    name = max(names, key=_report_sort_key)
    return Path(report_dir) / name, name[len("disk-usage-"):-len(".json")]


def _report_date(body: str) -> str:
    return _report_parts(body)[0]


def _report_rows(path: Path) -> "list[dict]":
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or not isinstance(doc.get("entries", []), list):
        return []
    return [row for row in doc.get("entries", [])
            if isinstance(row, dict) and isinstance(row.get("bytes", 0), (int, float))]


def _human(size: float) -> str:
    for factor, unit in ((1024 ** 3, "GiB"), (1024 ** 2, "MiB"), (1024, "KiB")):
        if abs(size) >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{int(size)} B"


def _start_report_run(report_dir: Path, state: dict, now: float) -> bool:
    """Start one detached disk-usage-report run at idle priority, at most one per gap; never wait.

    The start is recorded even when the script is gone, so a missing report cannot make the
    watch spawn a run on every pass."""
    started = _epoch(state.get("report_run"))
    if started is not None and now - started < REPORT_RUN_GAP:
        return False
    script = Path(__file__).resolve().parent.parent / "disk-usage-report.py"
    state["report_run"] = _iso(now)
    if not script.exists():
        return False
    try:
        Path(report_dir).mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            ["nice", "-n", "19", sys.executable, str(script), "--out-dir", str(report_dir)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def _kept_readings(state: dict, now: float, free: float) -> "list[list[float]]":
    """The readings of the last hour, oldest first, with this pass's reading added. A list
    with a reading of the wrong shape is dropped whole: one damaged entry must not stop
    every pass."""
    kept: "list[list[float]]" = []
    try:
        for ts, share in state.get("hour_readings", []):
            if now - ts <= HOUR:
                kept.append([float(ts), float(share)])
    except (TypeError, ValueError):
        kept = []
    kept.append([now, free])
    return kept


def _peak(readings: "list[list[float]]") -> "tuple[float, float]":
    """The newest of the highest readings: its time and its free share."""
    peak_ts, peak_free = 0.0, 0.0
    for ts, free in readings:
        if free >= peak_free:
            peak_ts, peak_free = ts, free
    return peak_ts, peak_free


def _fast_reason(state: dict, readings: "list[list[float]]", now: float,
                 free: float) -> "tuple[str, str] | None":
    """Why the pass speaks at once — ``critical`` or ``sharp`` — with the first line of its
    message, or None when neither reading is met. The critical remainder comes first."""
    if free < CRITICAL and "last_critical" not in state:
        return "critical", f"free space: {free:.2f}% free, below the critical {CRITICAL:.0f}%"
    peak_ts, peak_free = _peak(readings)
    if peak_free <= 0:
        return None
    if free > peak_free / 2:
        return None
    minutes = max(1, int((now - peak_ts) / MINUTE))
    plural = "" if minutes == 1 else "s"
    return "sharp", (f"free space: {free:.2f}% free, at most half of the {peak_free:.2f}% "
                     f"measured {minutes} minute{plural} earlier")


def _send(state_path: Path, state: dict, deliver, text: str, now: float) -> bool:
    """Try one delivery and record its outcome; whether it counted as sent."""
    try:
        delivery = deliver(text, cycle_id=f"disk-watch-{int(now)}")
    except Exception as exc:
        state["last_error"] = f"delivery failed: {type(exc).__name__}: {exc}"
        _write_state(state_path, state)
        return False
    sent = delivery.ok and delivery.notifier != notifiers.FILE_NOTIFIER
    if sent:
        state["last_send"] = _iso(now)
        state.pop("last_error", None)
    else:
        detail = f" ({delivery.detail})" if getattr(delivery, "detail", "") else ""
        state["last_error"] = f"delivery not sent: notifier {delivery.notifier}{detail}"
    _write_state(state_path, state)
    return sent


def _compose(now: float, free: float, threshold: float, start: float,
             removal_log: Path, report_dir: Path, state: dict, launch_report=None,
             first: "str | None" = None) -> str:
    """The four labelled parts, each degrading to a stated gap instead of silence; ``first``
    replaces the first line when the caller names the reason of the message itself."""
    hours = max(now - start, 0.0) / HOUR
    if first is None:
        if "threshold_bytes" in state:
            level, limit = _human(free), _human(threshold)
            if level == limit and free < threshold:
                level = f"{free:,} B"
        else:
            level, limit = f"{free:.1f}%", f"{threshold:.1f}%"
        first = (f"free space: {level} free, below the {limit} threshold since "
                 f"{_iso(start)} UTC ({hours:.0f} h)")
    parts = [first, _cleanup_part(removal_log, now)]
    report = _newest_report(report_dir)
    launch = launch_report if launch_report is not None else _start_report_run
    if report is None:
        if launch(report_dir, state, now):
            parts.append("consumers: no disk-usage report available; a new report run is started")
        else:
            parts.append("consumers: no disk-usage report available")
        parts.append("by hand: no disk-usage report available")
        return "\n\n".join(parts)
    path, body = report
    date = _report_date(body)
    rows = _report_rows(path)
    stale = date < datetime.fromtimestamp(now - DAY, timezone.utc).date().isoformat()
    if stale:
        launched = "; a new report run is started" if launch(
            report_dir, state, now) else ""
        parts.append(f"consumers: the newest report is of {date}, older than one day{launched}")
    elif rows:
        largest = sorted(rows, key=lambda row: row.get("bytes", 0), reverse=True)[:TOP]
        joined = ", ".join(
            f"{row.get('path', '?')} ({_human(row.get('bytes', 0))}, {row.get('label', '')})"
            for row in largest)
        parts.append(f"consumers: largest rows of the report of {date}: {joined}")
    else:
        parts.append(f"consumers: the report of {date} has no rows")
    loose = [row for row in rows if row.get("reaper_status") != "reclaimed"]
    stale_note = f"the newest report is of {date}, older than one day; " if stale else ""
    if not loose:
        parts.append(f"by hand: {stale_note}the report names nothing to free by hand")
    else:
        largest = sorted(loose, key=lambda row: row.get("bytes", 0), reverse=True)[:TOP]
        joined = ", ".join(
            f"{row.get('path', '?')} ({_human(row.get('bytes', 0))}, {row.get('reaper_status', '')})"
            for row in largest)
        parts.append(f"by hand: {stale_note}to free by hand, no reaper reclaims them: {joined}")
    return "\n\n".join(parts)


def check(now: float, free: "float | int", threshold: "float | int", *, state_path: Path,
          pressure_log: Path, removal_log: Path, report_dir: Path, deliver,
          opt_in_path: "Path | None" = None, launch_report=None, free_percent: "float | None" = None) -> bool:
    """One observation of the watch: record the recovery, date the shortage, send at most one
    message a day, and a message at once on a sharp fall or a critical remainder. Returns
    whether a delivery counted as sent (the file fallback never does).

    When ``free_percent`` is provided, ``free`` and ``threshold`` are bytes. The hourly
    series and fast alerts always use percentages of the same filesystem.
    ``launch_report`` replaces the default detached report launcher (tests inject a recorder);
    ``deliver`` receives ``(text, cycle_id=...)``.
    """
    if not opt_in.enabled(OPT_IN_KEY, opt_in_path):
        return False
    state = _read_state(state_path)
    threshold_bytes = int(threshold) if free_percent is not None else None
    if free >= threshold or state.get("threshold_bytes") != threshold_bytes:
        state.pop("below_since", None)
        state.pop("last_critical", None)
    if threshold_bytes is None:
        state.pop("threshold_bytes", None)
        state.pop("free_bytes", None)
    else:
        state.update(threshold_bytes=threshold_bytes, free_bytes=free)
    percent = free if free_percent is None else free_percent
    state["hour_readings"] = _kept_readings(state, now, percent)
    if free >= threshold:
        state["last_at_or_above"] = _iso(now)
        _write_state(state_path, state)
        return False
    start = _epoch(state.get("below_since"))
    if start is None:
        window = _window(pressure_log, now, threshold_bytes)
        start = _date_shortage(window, state, now)
        state["below_since"] = _iso(start)
        _write_state(state_path, state)
    last_fast = _epoch(state.get("last_fast"))
    if last_fast is None or now - last_fast >= HOUR:
        reason = _fast_reason(state, state["hour_readings"], now, percent)
        if reason is not None:
            state["last_fast"] = _iso(now)
            _write_state(state_path, state)
            kind, first = reason
            text = _compose(now, free, threshold, start, removal_log, report_dir, state,
                            launch_report, first=first)
            sent = _send(state_path, state, deliver, text, now)
            if sent and kind == "critical":
                state["last_critical"] = _iso(now)
                _write_state(state_path, state)
            return sent
    _write_state(state_path, state)
    last_send = _epoch(state.get("last_send"))
    if last_send is not None and now - last_send < DAY:
        return False
    last_attempt = _epoch(state.get("last_attempt"))
    if last_attempt is not None and now - last_attempt < HOUR:
        return False
    if now - start <= DAY:
        return False
    state["last_attempt"] = _iso(now)
    _write_state(state_path, state)
    text = _compose(now, free, threshold, start, removal_log, report_dir, state, launch_report)
    return _send(state_path, state, deliver, text, now)
