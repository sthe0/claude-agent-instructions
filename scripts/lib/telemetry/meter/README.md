# Local resource meter

Run the commands below from the checkout used by the SessionStart hook, with
`CLAUDE_CONFIG_DIR` pointing to the working profile. Keep that checkout available.
The meter works with `AGENTCTL_TELEMETRY=off`, which also keeps legacy checkouts
from launching the old sync. No vendor telemetry setting changes.

```sh
python3 scripts/telemetry.py meter init
python3 scripts/telemetry.py meter enable
python3 scripts/telemetry.py meter status
python3 scripts/telemetry.py meter report --hours 24 --limit 30
python3 scripts/telemetry.py meter disable
```

- `init` records the size of each existing source as it is discovered. It never advances
  an existing cursor past unread data. A partial line completes on a later append.
  `enable` also initializes a new store on its first pass.
- `enable` creates an explicit marker in the private profile directory
  `telemetry/meter/`. One process holds the profile lock and sleeps between passes.
  Concurrent starts share that lock. SessionStart and UserPromptSubmit can revive
  an absent worker. Both hooks share one launch attempt per 300 seconds, including
  a failed launch. They pass no prompt or session content to the collector.
  Without another prompt or new session, use `enable` to recover immediately.
- `status` shows worker liveness, last attempt, observed backlog and the most recent
  passes. `bytes` counts input data including cursor fingerprints. `disk_read_bytes`
  is the kernel's storage accounting for the collector, including filesystem metadata
  and SQLite reads. It may exceed the log budget on a cold machine. `peak_mib` is the
  process high-water mark. The backlog clock starts at discovery. Two consecutive
  increases in an overdue queue raise a warning.
- `collect` runs one explicit, bounded pass. If the collector lock is busy, the caller
  returns immediately. A worker tries once per 300 seconds. A page and its counters
  commit together. The collector stops early to leave headroom for cleanup below
  3 CPU seconds, 30 elapsed seconds, 16 MiB of log input and a 128 MiB address space.
  Kernel I/O waits can delay delivery of a timer. No replacement is started during a wait.
- `disable` removes the marker and wakes the worker. A running pass can finish.
  Status will show `running: false` after exit. Cursors and measurements survive.
  Re-enabling can catch up on journals that continued to grow while disabled.
  `AGENTCTL_METER=off` suppresses activity recording and startup in a single environment.
  To load changed worker code, disable, wait for exit and enable from the updated checkout.

The meter stores counters, short labels, session and task identifiers, event times
and hashed file positions. It does not copy prompts or command output. Storage stays
local. Direct pytest, verification checks, suites and engine commands can be nested.
Compare resource totals within a single scope. Missing prices and task mappings
are reported separately. See [accounting and archive operations](../README.md).
