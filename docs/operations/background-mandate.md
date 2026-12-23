# The background debt mandate

A standing, bounded authority for the agent to work through labelled backlog issues overnight and to open pull requests for the user to review. The design and its reasons are in [ADR-0008](../adr/0008-standing-mandate.md); this page is how to run it.

Nothing here merges, pushes to trunk or creates an issue. The user's merge of the PR is the only act that lands a change.

## Parts

| Part | Where | Role |
|---|---|---|
| Rules | `scripts/agentctl/mandate.py` | Pure bounds: the start gate, spend windows, eligibility, veto window, constitution, baseline-relative tests |
| Store | `scripts/agentctl/mandate_store.py` | Mandate record, audit logs, cycle lock, the stop mechanics |
| Verbs | `agentctl mandate-grant`, `-extend`, `-resume`, `-stop`, `-status` | The user's levers; `grant`, `extend` and `resume` are `--by user` only |
| Driver | `scripts/mandate-cycle.py`, package `scripts/mandate_cycle/` | One cycle: reap, baseline, fix eligible items, triage the rest, deliver a digest |
| Timer | `scripts/install-mandate-timer.sh` | `agent-debt-cycle.timer`, nightly at 01:00, runs `mandate-cycle.py run` |

State lives under `<agent home>/agentctl/mandates/<id>/` (default id `core-debt`; `$AGENTCTL_MANDATE_DIR` overrides the root): `mandate.json`, `events.jsonl` (audit), `labels.jsonl`, `items.jsonl`, `cycles.jsonl`, `cycles/<cycle_id>/commands.jsonl` (every external command the driver ran), `digests/<cycle_id>.md`, `notices/<cycle_id>.md` (refused-start notices), `redelivered/<cycle_id>.md` (re-sent digests), `cycle.lock`.

## Granting, watching, stopping

```
agentctl mandate-grant --by user      # creates the mandate: 14 days, $30/day, $120/week, 3 items/cycle
agentctl mandate-status               # the mandate, both spend windows, and whether a cycle may start
agentctl mandate-limits --by user --<limit> N  # change only the named limits (per-item caps, budgets, items per cycle)
agentctl mandate-extend --by user     # push the expiry out
agentctl mandate-stop                 # pause, disable the timer, kill a running cycle
agentctl mandate-resume --by user     # unpause and close the breaker
agentctl mandate-retry --issue N --by user  # let the cycle take issue N again after it failed
```

`mandate-stop` needs no `--by`: stopping is always allowed. A cycle that sees its mandate paused before an item takes nothing further. A cycle already inside a spawn is killed and its item is charged. The driver's change check reads the mandate record the stop rewrote as tampering, so that item is recorded as `state-tampered` and the breaker opens; `mandate-resume` clears both the pause and the breaker.

The breaker opens on a failure that says something about the cycle rather than about one issue, and stays open until `mandate-resume`. Cycle-level failure kinds are `spawn-error`, `infra` and `state-tampered`; an unknown outcome or kind opens it too. The item-local kinds (`tests`, `review-reject`, `constitution`, `permission`, `org-neutral`) are recorded and the cycle takes the next item. Three item-local failures in a row open the breaker as well, with the reason `3 consecutive item failures: #a, #b, #c`; a `pr-opened` row, or a cycle-level failure, ends the run, a `declined`, `overrun` or `limit` row neither extends nor ends it, and failures from before the last `mandate-resume` (or, if there was none, the grant) do not count. The reason is in `mandate-status` and in the next digest.

An issue whose latest attempt failed item-locally is not taken again: its candidate reason is `failed-before`, and the digest lists it under "Not retried (failed before)" with the command to allow it. Only the user lifts that, with `mandate-retry --issue N --by user`, which records a `retry-allowed` event; a later `declined`, `overrun` or `limit` row does not lift it, and a failure after the retry excludes the issue again. The cycle never calls `mandate-retry`.

## One cycle

1. **Gate.** Expired, paused, breaker open, daily or weekly budget spent, or cycle wall-clock exhausted: the cycle logs a `limit` event with the reasons and exits `0`, with no digest. A second cycle while the lock is held exits `3` and records nothing.
2. **Reap.** Dead mandate scope records, worktrees under the temp root and local `mandate/*` branches nobody has checked out are removed. Remote `mandate/*` branches with no PR are *reported* in the digest, never deleted.
3. **Plan check and baseline.** The driver validates every selected plan with the configured submission rules before running tests. A rejected template opens the breaker with status `plan-rejected`. The driver reuses the checked plans and the same base revision for the baseline and items. Each plan still goes through engine submission. A red baseline takes no item, still allows triage and leaves the breaker closed. Full pytest runs use `suite-gate-timeout-s` within the remaining cycle and item time. Baseline, item and rerun commands use the landing suite's CPU-based process budget with `cap-run.sh --own-tasks`. On Linux this accounts for concurrent sessions as their thread counts change. The driver rejects interrupted runs, missing reports and reports showing process or thread exhaustion. The digest includes the reason when a baseline fails.
4. **Fix, oldest eligible first** (the planning board's rank, when one exists). Each item runs as an *ordinary task* of the engine (see "An item is an ordinary task" below): worktree and branch, a parent engine session, a `linked` developer child, then one judgement, `mandate-cycle.py check-item --item-dir <dir>`. When it is green, the driver pushes the exact commit that passed (by sha, to the `mandate/<issue>-<date>` branch; a worktree that moved since fails the item as `state-tampered`), runs `gh pr create --base main` and comments on the issue linking the PR. The gate is re-evaluated before the next item.
5. **Triage.** Unlabelled owner-authored domain issues are judged in batches of ten, oldest first. A verdict is logged as a label row *before* `gh issue edit` applies it, and a short comment explains it and how to veto. Nothing is posted unless the org-neutral check of the comment is clean.
6. **Digest.** The items with outcomes, cost and PR links; the labels the cycle applied; what was triaged and how to veto it (`no-auto`); triage comments the org-neutral check held back; limits hit (daily, weekly, cycle minutes); overruns; open mandate pull requests; remote `mandate/*` branches with no PR; issues declined, each with its reason; issues not retried because they failed before; the mandate's expiry date, the breaker state and reason, and the kill switch `agentctl mandate-stop`. A cycle the gate refuses at the start writes no digest. It goes through the notifier and a copy is always written to `digests/<cycle_id>.md`. When the mandate expires within 3 days, the digest opens with an expiry warning and the `mandate-extend` command.

### An item is an ordinary task

The timer chooses its [own client](#choosing-the-nightly-client) once per cycle. It clears inherited session identities and binds the same host for the parent engine, its linked developer, independent reviewer and triage. The driver supplies `--host claude` at both `start` and `classify` for Claude Code. OpenCode uses the Core host marker. An installed Cursor client cannot take over either path. Tests and Git commands run outside the session binding.

The driver opens a parent engine session for the item: `start`, `classify`, `plan`, then `submit-plan` of the generated *item norm* (`norm.toml` in the item directory) and `approve --by mandate:<id>`. The mandate approves exactly that norm, bound to the running cycle: the cycle's repo is the repo the engine runs from, and the item's worktree is the one the cycle recorded as taken for that issue and directory. It skips only the presentation, grants-approval and plan-review blockers (`mandate_approval_problems` in `scripts/agentctl/mandate.py`). The developer is spawned as a `linked` child of the parent's stage 1 (ADR-0010), so it runs its own engine contour and its spawn spend (a nested thinker, say) is charged to the item and to the 24h/7d windows through `nested-spawn-cost` events.

Each engine ask of the child is answered by the pure rule `classify_ask` in `scripts/agentctl/mandate.py`:

- A *settled* ask gets its answer recorded as the mandate's, `mandate:<id>`, never the user's.
- An ask that is `exceeds-mandate` ends the item through `stop_disposition`. Effort spend or wall-clock ends it as `overrun`; `account-limit` ends it as `limit` and stops the cycle with no breaker; anything else is `declined` with the `exceeds-mandate` marker and a reason. None of these opens the breaker.

An account or rate limit seen in the new spawn's transcript ends the item the same way, as `limit` with reason `account-limit`.

A failed round is rejected with `agentctl reject --by mandate:<id>` and the child resumes, for at most `effort-replan-absolute` rounds. There is no size pre-check and no `needs-plan` decline: an over-bound diff is judged by `check-item`, not refused up front.

What the child is told and how it is priced:

- **The issue text.** The item norm's `knowledge` field carries `Issue #<n>: <title>` and the issue body (cut as `item_norm_toml` cuts them), and tells the child to run targeted tests during development and `check-item` at the end. The cycle independently checks the proposed tree before publication. The review spawn writes three plain lines as its final verdict, and its skill's own closing lines (approve or changes-requested, `Not checked`, the return marker) may follow them: `ISSUE-ASKS: <what the issue asks>`, `ADDRESSES-ISSUE: yes|no` and `VERDICT: accept|reject`. The driver reads whole key lines only, ignoring case, backticks, bold (also around the value), a list-item prefix and CRLF. The last `VERDICT` line wins, and the `ADDRESSES-ISSUE` line read is the last one before it, so a `yes` after the verdict is not read; an `ADDRESSES-ISSUE: no` or `VERDICT: reject` line anywhere in the reply still rejects, so a quoted `yes` or `accept` after the reviewer's own `no` or `reject` cannot overturn it. An issue line quoted back by the reviewer cannot count: `neutralize_marker` prefixes every line of the issue title and body that could be read as one of the three keys with `> ` before the text reaches any brief. Only `yes` together with `accept` opens the PR, and a `no` is a rejection carrying the issue's ask as its evidence.
- **A task id of its own.** A spawned specialist session is started with the task `<slug>-<first 8 of its session id>`, so two spawns from one prompt do not share one task accumulator.
- **The small-change contour path.** The child's brief names `classify --changed-lines <n>` → `next-stage` → edit → `record-result --status passed` → `verify-final`, and tells it to return `COMPLETED:` only at `RESOLUTION`. A `COMPLETED:` from any earlier node is a `contour-incomplete` ask: the child is resumed with a reminder and the item's round counter does not move (a spawn or minute cap still stops the item). A rejected small-change child works its difficulty from the item norm's done criterion and closes it with `replan` without `--plan`.
- **Spend.** Each worker or reviewer receives the smallest remaining allowance across the item and both rolling windows. Prior rounds and nested spawns count. The specialist ceiling can lower this further. Claude Code receives its native `--max-budget-usd`. OpenCode checks completed steps and reconciles the session store and separate marker calls. The last in-flight response can exceed the remaining amount. These are Core estimates, which may differ from the provider bill.
- **Missing prices.** OpenCode needs a reported cost or matching rates in `opencode-prices.toml` in the Core profile. An unknown step stops the worker. Before accepting a result the driver checks for a price from that dispatch. A missing price reserves the remaining allowance and blocks further paid work through the breaker. A recorded refusal before launch costs zero. An interrupted worker with no receipt reserves the remaining allowance as an overrun. Triage checks both rolling windows. Each OpenCode batch also uses the item ceiling, records its measured cost and applies no labels if the cost is unknown or reaches its limit.
- **Caps.** The default `item_minutes_cap` is 200 minutes. Use `agentctl mandate-limits --by user` to change it or any other named limit on the standing mandate. For a killed Claude worker with no cost row the cycle charges the usage its transcript shows, or the whole item cap if no usage can be read.

`check-item` runs, in order: the constitution check on the diff; the bound rule (production lines changed against `small-change-max-lines`, counted as in `scripts/agentctl/inline_class.py`; an over-bound diff passes only when the child's last approval stands on the parent norm); the org-neutral check of the added lines (the commit messages and the PR text are checked by the driver itself, after the commit and before the push); the suite compared to the cycle's stored baseline (one rerun of failing ids; a baseline-passed test id the item's own run never saw is *excused* when it maps to a module the diff touches, a rename counting both its old and new path as one module, and that whole module has no new failure -- one not-passing id that was not already not-passing on the baseline voids the excuse, and an id in an untouched module still fails); the gate scripts compared to the baseline. The item norm's negative control re-runs it with `--head <base_sha>` and expects red. An independent `code-reviewer` spawn must still say `VERDICT: accept`.

Every stopped item that changed files keeps its work as `salvage_patch` (`salvage.patch` in the item directory). It is fail-open: an error saving it is an event, not a failed item.

### A refused start sends a notice

A start the gate refuses also goes through the notifier, as a notice rather than a digest: it lists the reasons, since when the cycle has been blocked, and per reason the command that unblocks it (`mandate-resume` for `paused` and `breaker-open`, `mandate-extend` for `expired`, "clears by itself at <time>" for the budgets, `mandate-grant` for `no-mandate`). At most one delivered notice goes out per UTC day for the same set of reasons; a changed set, or a day on which the earlier notice only reached the `file` notifier or failed, sends again. Each delivery attempt is a `refused-notice` event, the cycle row gets `notice` = `sent`, `failed` or `suppressed`, and a copy lands in `notices/`. A notice is never recorded as a digest, so it cannot start a veto window.

### Re-sending an undelivered digest

```
python3 scripts/mandate-cycle.py redeliver-digest --cycle <cycle_id> [--json]
```

Use it when a cycle's digest only reached the `file` notifier or its delivery failed (`digests/<cycle_id>.md` exists but the delivery does not count). It sends the stored text, prefixed with a line saying the veto window counts from this message, through the notifier, writes `redelivered/<cycle_id>.md`, records the delivery (so the veto window of that cycle's labels starts from it) and logs a `digest-redelivered` event. A digest that already counts as delivered is not sent again (exit `0`, `sent` false); an unknown cycle or a missing stored digest exits `1`. It is a driver command, not an `agentctl` verb with `--by user`, because it changes no authority: it only re-sends text the cycle already wrote.

## Eligibility, in one place

An issue is taken when all of these hold: authored by the repo owner; carries `backlog` or `difficulty`; carries `auto-ok`; carries no `no-auto`; has no open PR referencing it; is not `severity:high` when the label was set by a cycle; and, when a cycle set `auto-ok`, a digest that announced it was **delivered through a non-file notifier** at least `veto_window_hours` (24) ago.

The last condition is why a machine with no notifier plugin never acts on its own labels: it fixes what the user labelled and keeps triaging, and the digests accumulate as files under `digests/`. To let the cycle's labels count, install a notifier.

## Notifier plugins

A notifier is a Python file in `${CLAUDE_MANDATE_PLUGIN_DIR:-<config root>/mandate-plugins}/notifiers/`:

```python
NAME = "chat"              # optional; the file stem when absent

def send(text: str) -> bool:
    ...                    # True only when the message was delivered
```

Discovery is sorted by file name and the first loadable plugin wins; a file that fails to import or has no `send` is skipped, and so is one named `file` (by `NAME` or by file stem: that name belongs to the built-in, which never counts as delivered). A plugin that raises, or returns false, makes that digest a failed delivery: the file copy is still written, and its labels stay ineligible.

Check what a cycle would use, and that it works, without a mandate or a cycle:

```
python3 scripts/mandate-cycle.py notify-test --json   # {"ok": ..., "notifier": ..., "counts_as_delivered": ...}
```

`counts_as_delivered` is false for the `file` notifier. Exit `1` means the chosen notifier did not deliver.

## Reviewing open nightly PRs

Run `scripts/mandate-cycle.py prs` for the open PRs from this checkout's GitHub repository, oldest first. Add `--json` for an array. This read works even if the mandate has expired or the timer is stopped. It never starts a cycle, changes a PR or runs a model.

The command queries every page of open PRs. It selects the repository's own `mandate/<issue>-<YYYYMMDD>` branches, including PRs whose titles have changed. The text shows the PR number, opening date (UTC), issue, title and link. A draft or a conflict reported by GitHub carries a tag. An unmarked PR may still be awaiting a mergeability check or human review.

To make the same command available as `nightly-prs` from any directory, link the standalone entry point into a directory on your PATH.

```sh
mkdir -p "$HOME/.local/bin"
ln -s "$HOME/claude-agent-instructions/scripts/mandate_cycle/prs.py" "$HOME/.local/bin/nightly-prs"
```

For a private greeting, add the following to the login profile read by your SSH shell (normally `~/.profile` for Bash when it has no earlier login file).

```sh
if [ -r "$HOME/claude-agent-instructions/scripts/mandate_cycle/ssh-greeting.sh" ]; then
    . "$HOME/claude-agent-instructions/scripts/mandate_cycle/ssh-greeting.sh"
fi
```

The SSH greeting (`nightly-prs --motd`) shows up to five open nightly PRs, newest first by creation time, and the total open count. Run `nightly-prs` without arguments for the full list, oldest first. `nightly-prs --json` also returns every open nightly PR.

The greeting runs once per interactive SSH login. It skips nested tmux and screen shells, noninteractive commands and redirected output. GitHub has two seconds to answer. A failed query shows a retry hint and leaves the shell available. Remove the profile block to disable the greeting.

## Dry run

```
python3 scripts/mandate-cycle.py run --dry-run --json
```

The preview reads the forge and board and reports the gate, client readiness, eligibility and proposed actions. The plan preview (`plan_check.checked`, `plan_check.problems`) uses the local `origin/main` even while the mandate is blocked. A blocked gate or plan problem leaves `would_take` empty. An unavailable client leaves both `would_take` and `would_triage` empty. The preview runs no tests or specialists, creates no labels and writes no cycle state. Without a mandate it evaluates a synthetic one.

Both the preview and `mandate-status` report `activity.consecutive_refusals` and `activity.last_item_cycle_end`. Refusal notices include these values and the stored breaker reason when available.

## Installing the timer

```
bash scripts/install-mandate-timer.sh              # env file + units, enable --now
bash scripts/install-mandate-timer.sh --write-env  # only ~/.config/agent-debt-cycle/env
bash scripts/install-mandate-timer.sh --uninstall  # disable and remove the units
```

Run it from the canonical checkout. The unit runs `%h/claude-agent-instructions/scripts/mandate-cycle.py run` and appends output to `~/.local/log/agent-debt-cycle.log`. The env file carries `PATH` and, when set in the installing shell, `CLAUDE_AGENT_HOME`, `CLAUDE_CONFIG_DIR` and `GH_CONFIG_DIR`. The cycle reads credentials from the `gh` config directory. The timer skips missed nights (`Persistent=false`).

## Choosing the nightly client

Place one of the following configurations in `~/.config/agent-debt-cycle/runtime.toml`. A running cycle keeps its selection. The next invocation reads the new file without reinstalling the timer. A malformed configuration or unavailable client stops the cycle before baseline checks or board changes. There is no automatic failover.

For a Claude Code wrapper, use its basename in `~/.local/bin`. It must preserve the isolated judge profile, worker settings, stdin, JSON output and budget flags.

```toml
runtime = "claude"
launcher = "claude-personal-codex"
```

Omit `launcher` for plain `claude` on PATH. If `runtime.toml` is absent, the old one-line `~/.config/agent-debt-cycle/launcher` still selects a wrapper. Without either file the default is plain Claude Code.

For native [OpenCode](opencode-host.md), keep the Core profile and its engine state (usually `~/.claude-agent`) when removing the Claude Code binary. Install the pinned OpenCode and the gate shim, check the [child probe and pinned mechanisms record](opencode-probe.md) (P6 must confirm the store and schema), and configure [provider access](opencode-credentials.md) in the service environment. The driver checks PATH and then `~/.opencode/bin`. It uses the medium tier in `opencode.local.toml` for the worker, reviewer and triage. The optional `model` overrides that tier for this cycle. Configure the low tier for marker extraction.

```toml
runtime = "opencode"
# model = "provider/model"
```

To test a switch, save the proposed file alongside the active one as `runtime.opencode.toml`. Run these checks with the same profile, PATH and credential references as the service.

```sh
python3 scripts/mandate-cycle.py runtime-check --json
python3 scripts/mandate-cycle.py runtime-check --config ~/.config/agent-debt-cycle/runtime.opencode.toml --json
```

These checks make no model call. They establish local readiness only. The OpenCode result includes `local_price_rows` for the medium and low tiers. A missing row requires cost data from the provider. Check the provider account, rates and quota separately. After a successful check, save the previous configuration and replace `runtime.toml` with the checked file. To revert, restore the previous file or remove the new one if you used the legacy launcher. Changing clients leaves the timer and mandate unchanged.

## What a failed item looks like

`items.jsonl` has one row per item. Every row carries `cycle_id`, `issue`, `branch`, `pr_url`, `cost_usd`, `duration_s`, `tests`, `review`, `excused_tests` (the first 10 excused test ids), `excused_count` (both are written before the gate decision, so a `failed` row carries them too; the rerun verdict does not hold an excused id against the item either) and `gates` (`constitution`, `org_neutral`, `lint`, each `pass`, `fail` or `not-run`); a gate that was never reached reads `not-run`. The raw exit codes of the baseline-compared gate scripts are in `gate_exit_codes`. `outcome` is one of `pr-opened`, `failed`, `overrun`, `declined`, `limit` and, for `failed`, a `failure_kind` (`tests`, `review-reject`, `constitution`, `permission`, `org-neutral`, `state-tampered`, `spawn-error`, `infra`). `declined` is an item stopped by an ask that is `exceeds-mandate` (the row carries the `exceeds-mandate` marker and the reason) or a developer that reported `INCOMPLETE` / `ESCALATE` / `CLARIFY` / `REPLAN`: the issue gets `auto-no` and the breaker stays closed. `overrun` is an effort spend or wall-clock ask; `limit` with reason `account-limit` is an account or rate limit, which also stops the cycle. Neither opens the breaker. A stopped item that changed files keeps its work as `salvage_patch`: `salvage.patch` in the item directory. Saving it is fail-open, so a failure to write it appears as an event and never changes the outcome. Resume with `mandate-resume` after reading the reason; allow a failed issue again with `mandate-retry`.
