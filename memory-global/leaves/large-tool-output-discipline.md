---
name: large-tool-output-discipline
description: "Keep bulky Bash output out of context and preserve the original exit status. Use separate controls for file reads and MCP. Bound large lines by bytes."
review_sources: [scripts/offload-large.sh]
type: reference
created: 2026-05-27
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Large tool-output discipline

Large tool results increase the context carried into later turns. Prefer a targeted query or an aggregate. Avoid retaining sensitive output in a shared scratch directory.

## When to wrap a command

Apply the wrapper proactively before running:

- A `find` / `rg` / an internal VCS's grep / an internal build-tool's grep that might match many files.
- A log tail or `juggler` / `monium` query that could return hundreds of lines.
- A `tracker-cli.sh` / a VCS-review-tool CLI / similar JSON dump where the model needs a few fields, not the entire blob.
- A `gh pr view --comments` / an internal VCS's PR-show command on a heavily-discussed PR.
- A `docker logs` / `kubectl logs` invocation.

Count bytes as well as lines. A single JSON record can exceed the intended preview size. Extract or cap the fields at the source where possible.

If you've already issued a command and the result was big (you see the cost in the next tool result) — the leak is already paid. Switch to the wrapper for the next call; do not re-run.

## How to use

The calling Bash process owns the pipeline status. For a combined success check, enable `pipefail` in that process. For the individual result, save `PIPESTATUS` immediately. The example below runs in a subshell and keeps both error paths.

```bash
(
    set -o pipefail
    if your_command 2>&1 | ~/claude-agent-instructions/scripts/offload-large.sh; then
        exit 0
    else
        codes=("${PIPESTATUS[@]}")
    fi
    if (( codes[0] != 0 )); then exit "${codes[0]}"; fi
    exit "${codes[1]}"
)
```

Tunables (env vars; defaults shown):

| Variable | Default | Effect |
|---|---|---|
| `OFFLOAD_THRESHOLD_BYTES` | 4096 | Below this, pass through unchanged. |
| `OFFLOAD_HEAD_LINES` | 40 | Lines kept at the top of the digest. |
| `OFFLOAD_TAIL_LINES` | 20 | Lines kept at the bottom of the digest. |
| `OFFLOAD_SCRATCH_DIR` | `/tmp/cc-scratch` | Where the full output is parked. |

Below the threshold the entire stream passes through. Above it the script retains a file and prints a line-based digest. The threshold is a switch, not a strict byte ceiling. For very long lines, use a bounded query or redirect to a private file, check the producing command and then read a bounded byte range.

## When you need the full bytes

Use the path in the digest. Request only the fields needed and limit bytes for unbounded lines. Remove private temporary output when it is safe to do so.

## What this doesn't fix

- **File Reads of known-large files.** The wrapper sits on Bash stdout; `Read(file_path)` does not go through it. For known-large files use `Read` with `offset`/`limit` directly, or read a small subset via Bash (`sed -n '100,150p' <file> | offload-large.sh`).
- **MCP tool outputs.** Those are returned directly to the model by Claude Code's MCP client; the wrapper cannot intercept them. The mitigation there is server-side filtering (e.g., `mcp__tracker__GetIssue` with field projection where the tool supports it) — see specific tool docs.
- **Repeated reads.** Some clients suppress repeated unchanged file reads. Verify this in the active client before relying on it.

## Why this is discipline, not a hook

The shell wrapper only sees its own stdin. Keep output limits at the tool or query that actually produces the data.
