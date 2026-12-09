# OpenCode hook parity

Difficulty removed: Claude Code wires a hook by event, matcher and script, and OpenCode has plugin events instead, so a gate that Claude Code enforces can be lost silently on OpenCode. The parity table says, for each wired hook, which OpenCode mechanism takes it over and on which execution paths that mechanism was seen to refuse. A checker fails the build when the table and the wiring or the probe record disagree. The decision is [ADR-0015](../adr/0015-opencode-host.md); the row format and the shim's refusals are in [integrations/opencode/README.md](../../integrations/opencode/README.md).

## The table

`integrations/opencode/parity.toml` is the Core layer's table. It opens with the probe tables copied from the pinned mechanisms record (`probe_paths` and `probe_mechanisms`) and then has one `[[row]]` per row of the installer's `DESIRED` list in `scripts/install-reminder-hooks.sh`. A row repeats the hook as the layer wires it, says in `difficulty` what goes wrong on the host if the hook is lost, names the OpenCode mechanism that carries it (`tool.execute.before`, `tool.execute.after`, `session.prompt`, `session.created`, `session.deleted`, `session.execution.succeeded`, `experimental.idle`, `permission.evaluate`, `child-session idle` or `none`) and lists the probe paths that mechanism covers.

A hook is **denying** when its event can refuse a call (`PreToolUse`, `PermissionRequest`), whatever the script does. Only a non-denying row may be exempt, with a `reason` and the gap it covers (`covers_gap`).

An execution path is one way the model can reach an action. The probe's path ids are: `root:shell`, `root:write`, `root:edit`, `root:read`, `root:glob`, `root:grep`, `root:webfetch`, `root:execute`, `root:execute-inner`, `root:skill`, `root:question`, `subagent:task`, `mcp:probesrv:touch`, `plugin-tool:probe_tool` and `child-run`.

## The checks

```
python3 scripts/hook-parity.py check --layer core            # plain rules
python3 scripts/hook-parity.py check --layer core --strict   # plain rules plus S1-S4
python3 scripts/hook-parity.py check --layer-root DIR        # another layer: DIR/hook-parity.toml
python3 scripts/hook-parity.py start-notice ROOT...          # the lines shown at session start
```

The plain rules are on whenever the checker runs: the rows equal the layer's wiring, `difficulty` is present, the mechanism is a known one, every listed path is a probe path and an exempt entry carries its fields and sits on a non-denying row. `check --strict` adds four rules: S1 a denying row is exempt or mapped to none; S2 a denying row misses a probe path (unless the row records it as switched off by a setting) or claims a path its mechanism did not refuse; S3 the mechanism is not in the pinned record with `fired` true (a denying row also needs `can_refuse`); S4 a non-denying row is mapped to none without being exempt, or a `PostToolUse` row misses a path the probe executed.

When a denying row cannot be mapped to a mechanism the record proves, the check is not weakened and the row is not exempted: the work stops and the row is reported with the record path (stopping rule K7). `child-run` and K7 are never accepted as gaps.

## Layers

The Core table covers Core's hooks. A Team or Personal layer that wires its own hooks carries its own table, `hook-parity.toml`, at its root, checked with `--layer-root`. At session start, `start-notice` shows each layer's table against its own wiring, so a layer with a missing or stale table is visible rather than silent. A layer's exemptions are listed by `agent-report.py opencode-defects` ([opencode-defects.md](opencode-defects.md)).

## Refreshing the table

1. Run the probe against the installed binary and pin the passing mechanisms record ([opencode-probe.md](opencode-probe.md)).
2. Replace the two probe blocks with the output of `hook-parity.py probe-header`.
3. Add or remove rows to match the installer, then run `check --layer core --strict` and the tests; `test_probe_paths_match_record` in `scripts/tests/test_hook_parity.py` fails when the header differs from the pinned record (it skips on a machine with no pinned record).
