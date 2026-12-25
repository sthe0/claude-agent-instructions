---
name: autocompact-threshold-policy
description: "Check when the client will compact conversation history. Measure remaining context after compaction and the actual threshold for that launcher and model."
review_sources: [scripts/apply-settings.sh, settings/base.json, scripts/spawn-specialist.py, scripts/lib/spawn_ceiling.py]
type: feedback
created: 2026-06-15
last_modified: 2026-12-24
last_verified: 2026-07-29
---

# Automatic context compaction

## Current guidance

Measure how much context remains after the client compacts a conversation. Allow room for the next tool result and review. A trigger near the retained context can cause repeated compactions. A very late trigger can leave too little space for the next step. Check the current client, launcher, model and child process separately.

- The [settings installer](../../scripts/apply-settings.sh) applies the base window when defined and removes two deprecated overrides. See [merge semantics](../../settings/README.md#merge-semantics) before proposing a change. Verify the effective values without exposing unrelated environment data.
- The Claude child path in `scripts/spawn-specialist.py` passes a window through `--settings`. The calculation in `scripts/lib/spawn_ceiling.py` assumes a particular client formula. Check the actual trigger for the client and model you use.
- Confirm when the active client reloads settings. Change a profile or restart a session only within the agreed scope. See [[claude-code-settings-env-precedence]], [[spawning-specialists]] and [[token-economy-plan]].

## Historical evidence

The following measurements describe specific Claude Code profiles from June and July 2026. They establish neither a universal floor nor a recommended window for other installations.

There are **two opposite failure modes**, both seen on 2026-06-17:

- **Thrash — compact every ~1–2 turns (a past ticket, session `323be019`, 9 compactions incl. 3 back-to-back ~1-min clusters; harness emitted its own "Autocompact is thrashing" warning).** Commit `e8abc05` set `window=200k` + `pct=75` + `DISABLE_1M=1`. Empirically the effective trigger **settled at ~90k** (the fire point converged to ~89–96k) and the post-compaction floor was **~88–96k** — trigger ≈ floor, so each compaction's output already sat at the threshold and re-fired next turn. The floor was driven up by **large retained tool outputs** (per the harness warning). Hand-fixed live, committed `fc7c5ce` + `83fa383`: `window=400k` (→ trigger ~304k), drop `pct`, re-enable 1M; later lowered to 300k (→ trigger ~224k) — both far above the ~90–97k floor. (Earlier this leaf claimed "~18 events" and "150k floor collision" — both were unverified and wrong; the count was 9 and the collision was at ~90k. Verified by transcript analysis.)
- **Overshoot — compact too late (earlier).** A long session ran to 199.9k/200k with no compaction. Not a code limitation: decompiling `claude.exe` confirms the main session *does* honor the percent override; the overshoot was **stale-env / config-drift** — `settings/base.json` held `70` while live `~/.claude-agent/settings.json` held `75`, and the session started before an effective value was in place.

## Empirical floor (5 sessions, 2026-06-17)

| Session | Window | Compactions | Fire point | Post-compaction floor |
|---|---|---|---|---|
| `323be019` (thrash) | small eff. | 9 (clustered) | settled ~90k | ~88–96k |
| `792e9dca` | 200k | 3 (spread) | ~150–157k | ~90k |
| `319e203c` | ~137k | 2 (spread) | ~135–137k | ~90k |
| `cd236088` | 400k | 1 | ~269k | ~97k |
| `8f669c26` | — | 0 (peak 121k) | — | — |

In this sample, the retained context was about 90–97k tokens once the prompt, summary and first reads were present. The summary alone understated it. Different tool catalogs, instructions, histories and retained files can shift this figure.

## Mechanism observed in the sampled main-session client

The fire **trigger** and the `/context` **"Autocompact buffer"** are two different quantities from two code paths — do not confuse them.

**Effective window** (`w1H`): `z = min(AUTO_COMPACT_WINDOW setting, model max) − min(maxOutputTokens, 20000)`. The output reservation `min(maxOut, 20000)` is **20000** (Opus maxOut default 64000). So `z = window − 20000`. When the setting is `auto` it is just `model_max − 20000`.

**Fire trigger** (`Rr4` tests `tokens ≥ nAq(z, opts)`):
- `nAq(z) = min( z − round(z · frac), zB8(z) )` where `frac` = `precomputeBufferFraction` (default **0.2**, flag `tengu_amber_rokovoko`).
- `zB8(z)` = `min(⌊z·pct/100⌋, z−13000)` if `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`/`testPctOverride` is set, else `z−13000`. (The override **is** consumed on the main session despite the "test" name.)
- For normal windows the fraction term binds: **trigger ≈ round(z·(1−frac)) = round((window−20000)·0.8)**. The flat `−13000` only dominates when `frac` is tiny (≤ ~0.046).

**`/context` "Autocompact buffer"** (`pF8`): a window-independent display reserve = `min(maxOut,20000) + 13000` = **33000** (shown as 33000/window, e.g. 11% at 300k). It is **NOT** `window − trigger`. Don't size against it.

- **frac is server-driven** (LaunchDarkly flag `tengu_amber_moleskin`); the binary only carries the 0.2 fallback. A larger live frac lowers the real trigger, so the computed trigger is an estimate — keep margin / verify empirically.
- **1M tier:** `CLAUDE_CODE_DISABLE_1M_CONTEXT=1` makes the 1M-capability check (`IR`/`bfH`) return false for Opus 4.7/4.8/Fable → model max = **200k**. With 1M on, model max = 1M, so the window setting governs. **2026-07-27:** the key still exists in the 2.1.220 bundle but is set **nowhere in this fleet** — `lint-settings-base.py` lists it in `DEPRECATED_ENV_KEYS` and `set-context-cap.sh` deletes it — so the 1M tier is live for every model that has it, and the window pin is the only thing capping the trigger.
- `CLAUDE_CODE_AUTO_COMPACT_WINDOW` is the **precedence-taking** knob: `min(setting, model max)`. Settable via env or `/config → Auto-compact window`. Value: `auto` or `100k…1M` (parser `sAq`). `autoCompactEnabled` / `DISABLE_AUTO_COMPACT` is the on/off toggle.

**Worked example (window 300k, no override, frac 0.2):** `z = 280000`; trigger `= min(round(280000·0.8), 280000−13000) = min(224000, 267000) = 224000`. Display buffer = 33000.

> verified by: decompiled `bin/claude.exe` functions `Rr4`/`nAq`/`zB8`/`w1H`/`WYH`/`MU`/`IR`/`bfH`/`sAq`/`pF8` and constants `Ks4=13000`/`js4=20000`/`lAq=0.2` (byte-offset extraction); floor ~90–97k and the thrash band ~90k verified empirically against 5 session transcripts (`compactMetadata.preTokens` + post-compaction input/cache) — 2026-06-17 session.

**Re-verified 2026-07-27 against client 2.1.220.** The arithmetic above is unchanged; the minified symbol names are not, so the older names stay recorded as what was verified on 2026-06-17 and the names in that build were: window resolution `o7` (returns `{window, configured, source}`, `window = min(model max, configured)`), effective window `vSe`, fire trigger `Mds(z, o) = min(z − round(z·o.precomputeBufferFraction), yfo(z, o))`, the pct/floor term `yfo` (`z − 13000`, or `min(⌊z·pct/100⌋, z−13000)` when `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`/`testPctOverride` is set), fraction lookup `Uds` with scalar fallback `$ds` and literal `Pds = 0.2`, window parser `Fds` (accepts `auto` or `100000…1000000`, constants `_fo = 1e5` / `Nds = 1e6`), output reserve `sOu = 20000`.

The one genuinely **new** finding: `frac` is no longer a single server-driven scalar. `Uds` reads flag `tengu_amber_moleskin` as a **table keyed by window size** — entries matched exactly on the resolved window with a `default` entry as fallback, and **separate `sdk` and `repl` values per entry**, so a spawned `claude -p` child and this REPL can run different fractions at the same window. Only if that flag is absent or malformed does it fall back to the scalar flag `tengu_amber_rokovoko` (`$ds`), and only then to the `0.2` literal. Practical consequence: the fraction is server-tunable in more ways than this leaf recorded, so the computed trigger stays an estimate and the margin above the floor is what keeps it safe.

## Per-model window table (1M re-enabled by `83fa383`)

Example from the July 2026 profile with a 210k pin.

| Model | Max window | Effective window (z = effW−20k) | Trigger ≈ round(z·0.8) |
|---|---|---|---|
| Opus 5 | 1M | min(210k, 1M)=210k → z=190k | **~152k** (1M tier on) |
| Opus 4.8 / 4.7 | 1M | min(210k, 1M)=210k → z=190k | **~152k** |
| Fable 5 | 1M | min(210k, 1M)=210k → z=190k | **~152k** |
| Sonnet 5 / 4.6 | 1M | min(210k, 1M)=210k → z=190k | **~152k** |
| Haiku 4.5 | 200K | min(210k, 200k)=200k → z=180k | **~144k** (sub-agent) |

These are estimates for the sampled catalog and settings on 2026-07-27. The server fraction, model limits and retained tool outputs can all change the available margin.
