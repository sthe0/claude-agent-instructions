# Pre-land full-suite gate

A change can pass review and its own tests and still break a test far from the files it touched; nothing ran the whole suite before the push. This gate runs the repository's test suite on the committed candidate before it lands on `main`, and refuses the landing when the candidate adds a failure the remote tip does not already have.

## Parts

- `scripts/lib/suite_gate.py` — the decision rule and the run, record and baseline handling.
- `scripts/lib/hermetic_run.py` — the namespace runner pytest runs in (§ Hermetic run).
- `scripts/suite-gate.py` — the CLI for `run`, `verify`, `check`, `show`, `waive` and `pre-push`.
- `scripts/lib/landing_gate.py` — the layer shared with the instruction smoke gate: binding a record to a candidate and a remote tip, the record store, the pre-push loop and the output defusing. The smoke gate (`pre-land-instruction-smoke-test.md` § Landing gate) is built on the same layer.
- `scripts/land-branch.py` and `githooks/pre-push` — the two places that enforce it.

## What the rule is

The suite runs at most twice in full (the candidate, and the remote tip as a baseline), followed by two serial reruns of the new failures only. The candidate runs in an isolated root built by `scripts/instruction-sandbox.sh` (a private clone, a fake HOME, a scrubbed environment: no `AGENTCTL_*`, no `PYTEST_ADDOPTS`, no `PYTHONPATH`). Only when it fails something does the remote tip run in a second root; that baseline is cached per tip sha. Failed test ids are subtracted:

- a failure the tip's baseline also has is **absorbed**: it is not this candidate's doing and does not block;
- a failure the baseline lacks is **new**; so is every test the run collected but never finished (no `call` line in the per-test report, or a `setup` that skipped or failed), such as one that killed pytest. The new ids are rerun in **two fresh serial rounds**, each one pytest process (`-p no:xdist`, no slot, its own `cap-run.sh` timeout outside the 7200 s clock) on the same sandbox, candidate and tip. An id that fails either round is **confirmed** and blocks (FAIL). An id that passes both is **unconfirmed**: it no longer holds the landing (PASS when nothing is confirmed) and is journaled (§ The flaky list). A report with no `collected` lines, or a rerun that does not complete, is UNAVAILABLE, never a pass. The remote tip is re-read after the reruns; a tip that moved makes the run UNAVAILABLE. The record is bound to the pair (candidate, tip).

Outcomes follow the smoke gate: PASS, FAIL, UNAVAILABLE. UNAVAILABLE (a timeout, a bad pytest exit, a failed build, a run without a per-test report, a moved tip) is admitted only under a waiver with a reason (`run --waiver`, `waive --sha … --reason …`, `land-branch.py --suite-waiver`). FAIL is never admitted. Fail closed: a missing, unreadable or inconsistent record and any git error refuse.

## The record

`suite-gate.py run` writes `<git common dir>/suite-gate/<candidate sha>.json` (`suite-run/v1`). A record admits a landing only when it names the candidate, was built on the *current* remote tip and has an admitting status. A remote that moved on makes it stale and the suite runs again. The candidate must contain the remote tip; otherwise merge it and rerun.

The record also says what the run cost: `cpu_s` (CPU of the run's process tree), `peak_disk_mb` (largest size of the sandbox, sampled every minute), `slot_wait_s` and `slots_held`, the instants `queued_at`, `slots_acquired_at` and `timeout_started_at`, the `pytest_argv` it ran, and whether it was `hermetic` (with `hermetic_reason` when not). The verdict part: `new_failures` (the confirmed ids), `unconfirmed`, `unfinished` and `reruns` (per id: `first_run` `failed` or `unfinished`, `failed_rounds`, `result` `confirmed` or `unconfirmed`). Beside it lie `<sha>.log`, `<sha>.junit.xml` and `<sha>.tests.jsonl` (one line per collected test and per test phase, keyed by pytest node id; `scripts/tests/_test_report.py`).

A disk scan has five seconds. At exit, waiting for a scan already in progress
and starting the final scan share one five-second budget. A timeout or failed
scan sets `disk_sample_incomplete`. The peak is the maximum of the completed
measurements, or null if none succeeded. Disk sampling does not decide the
test verdict or change sandbox cleanup.

## The flaky list

A test that fails once and passes twice is a flake, and no one learns of it from a gate that simply admits the landing. `scripts/lib/flake_list.py` keeps the trace in two places:

- the **journal**, machine-local: `<git common dir>/suite-gate/flaky-pending.jsonl` (the file `SUITE_GATE_FLAKY_JOURNAL` names, when set). The gate appends one line per unconfirmed id (id, candidate, tip, date; a unique entry id). Appending is best effort: a journal that cannot be written is reported and never changes the verdict. The gate never writes `scripts/tests/flaky.toml`.
- the **list**, `scripts/tests/flaky.toml`: one line `"<id>" = { count, first_seen, last_seen }` per test under `[flaky]`. Listing gives no extra treatment: a listed test that fails both reruns still blocks. The landing prints each listed entry whose `count` reached 3 (`REVIEW_COUNT`), so a person decides to fix or delete it.

`land-branch.py`, once the candidate contains the remote tip (the tip is merged into the candidate when the branch lacks it) and before the gate, folds the journal into the list: the entries whose ids no commit in the remote trunk carries yet become one separate commit on top of the candidate, `tests: record flaky tests` (an unlisted id is added with the journal's count and first and last seen dates; a listed id's `count` is raised by the journal's count), with a `Flake-Entries:` trailer naming the folded entry ids. The suite gate then judges that commit, and it is what lands. An entry the remote trunk already carries is dropped from the journal on the next landing, so folding is idempotent. A journal that cannot be read is reported and does not hold the landing.

## Worker slots

Both slot settings default to `auto`. Each new run checks CPU affinity and the tightest visible CPU quota. Two thirds of available CPUs form the shared pool and one third is the per-run maximum, both rounded down to at least one. With 12 CPUs the limits are 8 and 4, with 6 they are 4 and 2. Positive integers can override either fraction within the available capacity.

The queue groups work by session. Set `CORE_TEST_OWNER` to the same stable
task name in controllers that dispatch work across sessions. Otherwise the
limiter uses the host session ID, tmux pane or working directory. Only a
digest is written to the pool. When a task has more workers than a queued
neighbour, or a tie after its last grant, it yields one turn. The displaced
request keeps its place. An exclusive request fences off later arrivals.
The kernel releases the ticket lock on process death. The next scheduler
discards abandoned tickets. Old clients share the same slot and queue
locks, although a client without a ticket cannot participate in turn taking.

For an automatic pool, the scheduler samples Linux CPU steal on demand at
least 15 seconds apart. If two successive intervals both lose at least 10%
of CPU time to the hypervisor, it discounts the smaller loss, capped at 50%,
before recalculating the automatic limits. On 16 CPUs a sustained 20% changes
10/5 to 8/4. The next low reading restores the normal limits. Missing, reset
or stale counters (over 120 seconds) disable the discount. There is no
background sampler. Existing holders keep their grants. A fixed request
can run alone if it exceeds the temporarily reduced capacity.

`python3 scripts/lib/test_slots.py held --json` reports base limits,
`effective_total`, `effective_per_run`, sustained `steal_pct`, current
holders and pending requests with owner digests, sizes and wait times.
The opt-in local meter also records the owner digest and, for suites,
the revision, purpose and whether reuse was requested.

A full run takes up to `test-slots-per-run` worker slots of the machine-wide `test-slots-total` (`scripts/lib/test_slots.py`) before pytest starts, waiting in a queue while other runs hold them, and runs with as many xdist workers as it holds; its timeout starts once it holds them. While it waits it prints the holders' pids every minute; after `test-slots-max-wait-s` (14400 s) it gives up and the run is UNAVAILABLE, naming them. pytest inherits the slot descriptors, so a gate killed mid-run leaves the slots held until its pytest tree exits. The reruns of new failures are serial and take no slot. Every other parallel `pytest` of `scripts/tests` takes slots the same way, so a gate and an interactive run share the limit. pytest runs under `scripts/cap-run.sh`. That script caps the user's machine-wide thread count at its count on entry plus a headroom, so a run started later spends from the headroom of the runs already going. For this reason a run that holds slots gets the per-run headroom (`fanout-cap-extra-tasks`, read from config) once for every full share the slot holders together can run, `ceil(test-slots-total / test-slots-per-run)`; threads grow with workers, and runs that hold no slot are not counted. `python3 scripts/lib/test_slots.py held` shows who holds which slot.

An automatic full suite or auto-parallel pytest with a capped share of at
least four can start one worker short after five minutes or two workers short
after ten. With eight slots, a four-worker suite and two serial controllers
leave room for a two-worker suite. Only the owner of the queue lock can take
a smaller share. It takes the largest available grant up to its cap.
Explicit reservations and inherited counts are unchanged.

Once pytest exits, the runner returns spare slots to the queue and keeps one
for the final disk measurement, trace processing and result storage. The
record keeps the count used by pytest. An inherited reservation stays under
its owner's control.

An xdist worker passes one slot to nested pytest and to CPU-heavy mutation pools.
A standalone pool takes slots from the same queue. Reservations held under an
older, higher limit still count toward the current budget. To test an older
checkout, change into it and run
`python3 /path/to/main/scripts/lib/test_slots.py pytest -- -n auto scripts/tests`.
The launcher uses the main checkout's budget and runs the older checkout's tests.
This launcher also runs the fallback clone for a mid-task check.

Start temporary controllers that use the slot protocol from the current main checkout:

```sh
python3 /path/to/main/scripts/lib/test_slots.py run --slots 2 -- python3 old-controller.py
```

The outer command acquires the reservation before the controller imports its copy
of Core. The controller must honor the granted share (`CORE_TEST_SLOTS_HELD` or
the count returned by `test_slots.acquire`). The share may be smaller than the
requested number. Omit `--slots` to request the current per-run maximum.
Use one invocation per job to release capacity between jobs. A controller that
clears the environment and opens a separate mount or PID namespace must relay
the grant to its child and respect it when choosing workers.

For a foreground check known to finish quickly, opt in to a hard deadline.

```sh
python3 scripts/lib/test_slots.py pytest --short-timeout-s 30 -- -n0 scripts/tests/test_result_store.py -k interpreter
python3 scripts/lib/test_slots.py run --slots 1 --short-timeout-s 20 -- python3 -m compileall -q scripts/lib
```

The deadline applies even on an empty queue. It starts at execution, accepts
2 to 30 seconds, and reserves the final second for TERM before a forced stop
by the system `timeout` utility. Use only for a single worker and foreground
children in the same process group. If another session is queued and a new
automatic grant of three or more would fill the pool, it leaves one slot
available. With no backlog the entire pool can be used. A bounded check can
take one turn ahead of a pending request, including the first free slot when
all workers were busy. It cannot displace a running worker, jump an exclusive
request or borrow from a different pool size. The previous last-slot lending
protocol remains available for older clients. Omit the option for ordinary
scheduling. Unbounded jobs never opt in based on past speed.

For direct pytest in older linked worktrees, install the optional pytest11 plugin
with `~/.venv/bin/python scripts/lib/install_worktree_limits.py` from the main
checkout. It builds offline and binds to this Git common directory. It checks
the worktree backlink and defers to the native hook in current checkouts.
It only affects new pytest processes using that interpreter and plugin autoload.
Dedicated clones and controllers that reserve their own slots before pytest
keep their original limits by default. Use the launcher above when plugin
autoload is disabled. To disable the bridge for one process set
`CORE_PYTEST_WORKTREE_LIMITS=off`. To uninstall it run
`~/.venv/bin/python -m pip uninstall core-worktree-limits`.
Installing or removing a distribution changes the suite environment fingerprint.

For pinned controllers whose source must stay unchanged, the same installer
accepts `--controller-dir /absolute/path/to/controllers`. This opts in one
directory, with no descendants. It adds a wheel-owned Python startup check
for the script path. Matching scripts also verify the real parent, owner,
device and inode. Only the legacy `scripts/lib/test_slots.py` queue protocol
is adapted, at acquisition time. The old config remains readable and the
controller keeps its original timeout. A current module or a private pool
is left alone. Reinstall after replacing the directory, or reinstall without
`--controller-dir` to remove this early check while retaining the pytest plugin.
The early check requires a new Python process with site initialization enabled.

## Hermetic run

A test that reads the live repository (its refs move with every landing), the agent home or the network passes on the machine that holds them and flakes when other sessions work; the verdict then depends on them, not on the candidate. pytest therefore runs inside `scripts/lib/hermetic_run.py`: a private user, mount and network namespace (entered from inside the Python process; the command-line `unshare` is refused here) in which an empty read-only filesystem is mounted over the source repository's work tree, its git directory, the canonical checkout and the agent homes (the configured config root and both default agent directories under the real home), and only loopback is up. A read of a hidden path through a symlink, an environment variable or a relative path reads an empty directory. The sandbox clone keeps reading the source's objects through alternates, so only that objects directory is bound back into the sandbox, read-only (a bind that cannot be made read-only fails the run, it is never left writable); the source's refs and work tree stay hidden. Not hidden: the rest of the home (the user site holds pytest and xdist), and `/proc/<pid>/root` of a process outside the namespace (there is no PID namespace). The mounts exist only inside pytest's own mount namespace.

The runner exits 125 when it itself fails (namespaces refused, a mount refused, the command not startable), so the gate reports `the hermetic runner failed before pytest ran` and the run is UNAVAILABLE, not taken for pytest's own exit 2.

**Where the namespaces are unavailable the gate does not stop: it runs unhidden, and says so.** It prints `NOT HERMETIC: <reason>` on stderr when the run starts, writes `hermetic: false` and `hermetic_reason` into the record, and `suite-gate.py run` and `check` end the decision line with `[NOT HERMETIC: <reason>]` (`SUITE: ADMITTED (PASS) [NOT HERMETIC: …]`). Read such a PASS as the weaker, pre-isolation verdict: tests that read the live repository ran against it. `scripts/tests/gate_speedup_control.py hermetic-run` never accepts a non-hermetic run.

## Selected pytest checks in agentctl

For plain file checks in this repository, `record-result` and `verify-final`
use shadow comparison in the default `AGENTCTL_SHARED_PYTEST=auto` mode.
A read-only lookup in the gate store
predicts passes. The original command still runs. When pytest produces a report,
`stage_pytest_reuse` and the `pytest_reuse` field of `verify_final_check` record
counts for collected tests, predictions and discrepancies. A discrepancy creates
`suite-gate/selected-reuse.blocked` under the common Git directory. Inspect the
failure before removing that marker. Set the variable to `off` to skip this mechanism.

Opting into `AGENTCTL_SHARED_PYTEST=isolated` runs eligible file checks on the
clean commit in the gate sandbox with a restricted environment and all slow
tests enabled. Each worker collects its own current selection, including `-k`
and parameters. A genuinely empty selection retains exit 5. Only successful
tests with complete traces can populate `suite-gate/results/checks`. This store
is separate from the landing gate. Its key includes the execution environment
and current dependency digests. The same selection on the same commit waits for
its predecessor, then checks the checkout and store again. A killed holder
releases the lock. Dirty trees, unavailable isolation, required output files,
negative controls, compound shell commands and unsupported options take the
ordinary command path. The gate's serial failure confirmations always run fresh.

## Reusing test results in a full verification check

Start with the affected tests during iteration. When the whole suite is needed,
`bash scripts/tests/run-midtask-suite.sh` checks committed HEAD even if local
edits exist. It consults the shared isolated result store and prints the counts
of executed and reused tests. The existing exception for failures in
`scripts/tests/test_self_diagnose.py` applies only to this convenience script.
Explicit environment overrides or unavailable isolation select its local
clone path before execution. A failed, incomplete or superseded isolated run
never starts a second suite. The intermediate check watches HEAD when it
reports waiting for slots and checks again immediately before pytest and
after it finishes. A superseded revision gives no green result.

Landing checks stay pinned to the requested commit. Two overlapping ordinary
`suite-gate.py run` calls can share a new isolated PASS published for the same
commit and base while the second waits. A later serial `run` still executes.
Explicit `--no-reuse` requests and isolation controls still run fresh. Keep
these for steps that require them. Never use an intermediate result in place
of the required landing record.

Run `python3 scripts/suite-gate.py verify` in a clean Core checkout when a
verification script needs the current list of failing tests. Use `-C DIR` to
target another worktree of this repository. The command prints one JSON object.

| Exit | Status | Evidence |
|---|---|---|
| 0 | `passed` | `sha` and an empty `failed` list |
| 1 | `failed` | `sha` and the complete failing test IDs in `failed` |
| 2 | `unavailable` | `reason`, with no authoritative failure list |

Only consume the first two outcomes after checking the matching status and
commit. Treat absent output, malformed JSON, collection or fixture errors,
interruption and any other exit as unavailable. A regression wrapper can compare
the failing IDs against its own approved baseline. The command performs no
baseline subtraction, retries, remote lookup or admission. Landing still needs
the required suite and smoke records.

The runner collects the suite in an isolated clone and consults the full-suite
store after acquiring CPU slots. It validates test dependencies and the
environment again, executes misses, and preserves failures. Verification and
landing of the same commit share a lock. A dirty checkout, changed HEAD,
blocked reuse or missing isolation makes explicit verification unavailable.
The JSON `metrics` include tests run, reused and stored, mandatory rerun reasons,
and seconds spent building, waiting for slots and running tests.

The optional local resource meter and verification metrics include a short
`reuse_group` digest of the candidate commit, environment, suite or selected
scope and sorted IDs of both executed and reused tests. Group matching suite
events across sessions to spot repeated work. A check event can describe the
same execution, so do not sum both. The digest never authorizes reuse.
`reuse_misses` counts mandatory reruns, tests without a candidate, candidates
with no valid key (including expiry), and hits executed despite a prediction.
The meter only adds these counts, the digest and bounded status labels to its
local activity log. Test names, commands and exception text stay out of it.

The store indexes the environment digest, test ID and recording time. A full
run reads candidate IDs for its own environment before loading dependency
lists. The first writable open adds the index to an existing store in place.
Within one write transaction, consecutive identical dependency lists share
their serialized and compressed bytes. Each test keeps its own key and result.
Collection, dependency checks and the age limits for catalogue results still apply.

In a traced full run, the reuse plugin schedules remaining cases marked
`core_trace_first` before the other tests. This lets the agreement mutation
checks run before unrelated reads accumulate in each worker. The tracer still
records every dependency. Any unexplained read or external command prevents
reuse. Selected runs, explicit filters and seeded shuffles keep their order.

Isolated checks inherit the executable search path, user name, time zone and
locale. The cache key includes a digest of those inputs and the interpreter
path. For a virtual environment with matching local `python` and `python3`
aliases, both the fingerprint and pytest run with that environment's `python3`.
When an absolute search path exposes only the matching base `python3` and
neither `python` nor `pytest`, the sandbox puts the venv containing pytest
first. An explicitly positioned venv or a custom launcher keeps its position.
The suite sandbox drops temporary Codex launch directories, duplicate
search entries and terminal identifiers. It applies `LC_ALL` to `LANG` when set
and keeps the first usable bundled `rg` in search order. When that Codex
directory holds just one regular executable ELF file of at most 32 MiB,
the sandbox takes a private copy. The key records its SHA-256 digest and
search position, so two Codex releases shipping identical bytes can share
results. A different binary or a different search order changes the key.
For symlinks, wrappers, extra files or a failed copy, the child and key
retain the original directory. The caller's shell stays intact.
Other session variables are excluded from the test environment.
The tracer records pytest configuration as data, including absent configuration
files along the path from each test up to the repository root. A run without
isolation executes without serving shared passes.

An extra module on `SUITE_GATE_EXTRA_PYTHONPATH` may change test behaviour
without changing any distribution version. Explicit verification declines this
override. The gate runs all tests in this case. Experiments that need reuse
must supply their own `CORE_RESULT_STORE` outside the shared results directory.

In `auto` and `isolated`, a cacheable full check such as
`python3 -m pytest scripts/tests -q` can reuse the full store. The command
must ask for success, with no negative control. Only presentation flags and
an optional leading `cd` to the exact absolute venue are allowed. The checkout
must be clean and share the engine's Git directory. Python or pytest
overrides, custom test inputs such as `AGENTCTL_CAP_BASIS` and `SYNC_SCRIPT`,
opt-in tests, golden regeneration, mutation controls, an explicit worker
count, shell clauses and wrappers keep the ordinary command path in `auto`.
When adding an environment variable that selects tests, fixtures or external
programs, cover it in `shared_pytest._auto_overridden` and its regression
tests so isolation cannot silently drop the input. The launcher and environment are checked
before looking up a session green. An interrupted or inconsistent isolated
suite fails verification without launching a second full run.

Set `AGENTCTL_SHARED_PYTEST=shadow` to restore ordinary full commands with
file predictions, or `off` to disable both. The automatic and explicit
isolated modes have distinct session cache keys. For a wrapper that needs
the list of failed tests, use the explicit `suite-gate.py verify` command.

## What is exempt

A landing that changes only `.md` files under `memory-global/` or `docs/` is exempt (the memory/docs-only case): such files cannot fail a test. The decision reads git's own path list over the whole range, counts both sides of a rename and every deletion, and treats an empty change list as required. It cannot be requested. A repository without `scripts/suite-gate.py` in either the tip or the candidate tree is not gated at all.

## Landing

`land-branch.py` fetches the remote tip once and merges it into the candidate when the candidate lacks it (a merge that conflicts stops the landing: nothing is merged or pushed), folds the flaky journal (§ The flaky list), then runs the suite gate, then the smoke gate, and pushes only when both admit. The suite line (`SUITE: ADMITTED …`, `SUITE: exempt (memory/docs-only): <files>` or `SUITE: not required …`) is printed before the smoke line and the push report; a refusal or a gate error exits 2 with `NOT-LANDABLE: suite gate: …` and nothing is pushed. `--suite-waiver "<reason>"` and `--suite-timeout <seconds>` pass through to the run (default 7200 s per run, counted from when the run holds its worker slots; config key `suite-gate-timeout-s`). `--check` additionally prints a `SUITE-STATUS:` line from local state and never runs the suite.

## The hook

`githooks/pre-push` reads the pushed refs once and feeds the same lines to both gates, runs both even when the first refuses, and fails when either refused, so a refusal of one gate does not hide the other. A raw `git push` of an unrecorded candidate is refused with `pre-push: to land a change run: python3 scripts/suite-gate.py run`.

## Leftovers and the kept store

A run removes what it made. Its sandbox (the clone and, beside it, `<sandbox>.owner`) lives only as long as the run: the run holds an exclusive `flock` on the owner file, so a killed run's lock is released by the kernel and the next run finds the sandbox dead and removes it. A sandbox is removed by that sweep only if it has an owner file of the same user and the lock is free; one without an owner file (a concurrent run of an older gate) is never touched. The owner file is created under a temporary name, locked and only then renamed to `<sandbox>.owner`, so an owner file a sweeper can see is always already locked, whichever repository's run sweeps (the temp directory is shared by all of them); a sandbox being created is never taken for dead. A removal that fails (a read-only entry is retried writable) keeps the owner file, unlocked, so the next sweep retries, and warns. `SUITE_GATE_KEEP_SANDBOX=1` keeps the sandbox of the run for inspection; the next run's sweep removes it.

What the store under `<git common dir>/suite-gate/` keeps is bounded at `suite-gate-keep-max-mb`, trimmed after each run, least recently used first (a baseline cache hit counts as use). The files each candidate run keeps at the top of the store (record, log, JUnit XML, per-test report) count and are evicted like the rest, except those of the candidate and of the tip being decided; the same holds for the baselines of the two. A group of files is evicted only while the eviction holds its `.lock` (a run holding it keeps its files) and only if no file of it is newer than when it was listed; lock files are never unlinked. A store still over the bound with nothing left to evict says so on stderr. Partial evidence copies of dead processes, and those older than `suite-gate-timeout-s`, are removed. A FAIL run copies its log, failure list, JUnit XML and core tree to `suite-gate/evidence/<candidate>/` before the sandbox goes; the newest `suite-gate-failure-evidence-runs` of these are evicted last, oldest first, and only when the store still exceeds the bound without them. A store registered with `gate_retention.register_store` is trimmed by the same rule. `scripts/tests/gate_speedup_control.py disk-series` runs a pass and a fail in a private /tmp and checks that it ends empty and the store stays inside the bound.

## Cost

A landing that needs the suite pays its wall-clock inside the `land-branch.py` call, plus any time queued for worker slots: one run when the candidate is clean; when it has failures, also a baseline run on the tip (skipped when that tip's baseline is cached) and two serial reruns of the failures the baseline lacks, so up to two full runs and two reruns. Callers that wrap the landing with a short timeout must expect that, or run `suite-gate.py run` first and land the recorded commit.

## Not covered

- **Anything the suite does not test.** A green suite shows no regression in what is tested, nothing more.
- **A failure that already exists on the tip.** It is absorbed by id. A candidate that makes an already-failing test fail for a new reason, or a scanner-style test that already fails on the tip and now also fails on a new violation, passes the gate.
- **Flaky tests.** A new failure that passes both reruns is admitted and journaled; a test that fails in either rerun blocks. A flake that fails only when the machine is loaded can still land, once, and only the flaky list tells anyone.
- **Races between landings.** The record is bound to the tip at run time. Two candidates admitted against the same tip can still break each other once both land; there is no merge queue, and the second landing is only re-run when the first has moved the tip.
- **Memory/docs-only landings.** They run nothing; a test that reads a markdown file's content is not exercised by such a landing.
- **A suite that cannot run here.** A missing `pytest-xdist` or a failed sandbox build is UNAVAILABLE, not a verdict on the candidate.
