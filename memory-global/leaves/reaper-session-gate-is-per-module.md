---
name: reaper-session-gate-is-per-module
description: A flagless hook-reaper probe runs EVERY ungated due reaper, not just the session-gated module — probes are ~1s only after a wiring pass refreshed the stamps
type: reference
created: 2026-12-03
last_verified: 2026-12-03
---

**Difficulty removed:** an r13-style verification check that subprocesses
`hook-reaper.py` flagless to "prove the gate refuses a session" assumed a
refused-cell probe is a cheap silent no-op. It is not: the SessionStart
session gate (`reaper/runner.py` `execute_pass`, the `due` set) admits or
refuses **per module** — only modules carrying `SESSION_SOURCES` are gated;
builtin reapers (`opencode_probe_roots`, `ya_orphan_builds`, …) admit **any**
session, and their throttles are plain 24h stamps.

**Consequences:**

- While an ungated reaper's throttle is elapsed, every flagless probe pays the
  whole duty — the builtin `opencode_probe_roots._judge →
  liveness.sweep_holders` sweep alone runs past a minute (faulthandler
  traceback verified 2026-12-03). Twelve probes × nine check runs blew a
  600 s subprocess timeout (exit 99) when the control ran before the wiring
  pass.
- **After** a real wiring pass all stamps are fresh → a refused cell leaves
  `due` empty → the runner prints `THROTTLED_SENTINEL` and exits 0 in ~1 s.
- A gate-admitted wiring pass is **machine-wide**, not module-isolated:
  `_print_summaries` prints one `NAME: …` summary line per **due** reaper, so
  a genuine capture's stdout starts with whichever reaper is discovered first
  (the builtin layer is discovered first) — never assert "empty or the
  module's own summary" on a real flagless capture; the module's stamp mtime
  is the evidence its gated pass ran.
- `CLAUDE_REAPER_PLUGIN_DIR` isolates only the **plugin** layer; the builtin
  layer always loads — the plugin test suite's `PLUGIN_ONLY_HOOK` shim
  (plugin-layer-only discovery + in-process liveness stubs) is the hermetic
  pattern for cheap runtime gate certification; `--only NAME` certifies
  nothing about the gate (manual ⇒ the session gate is skipped entirely).

**How to apply:** sequence any real-probe check **after** the wiring pass;
bound each probe (~120 s) and read a timeout as "ungated reapers were due —
run the wiring pass first", not as a retry signal.