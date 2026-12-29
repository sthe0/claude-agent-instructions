# OpenCode host: hook parity

Difficulty removed: Claude Code wires a hook by event, matcher and script. OpenCode has plugin
events instead, so a gate that Claude Code enforces can be lost silently on OpenCode. The parity
table says, per wired hook, which OpenCode mechanism takes it over and on which execution paths
that mechanism was seen to refuse.

## What is here

- `parity.toml` — the Core layer's table: one `[[row]]` per row of the installer's `DESIRED` list
  (`scripts/install-reminder-hooks.sh`), 44 rows, preceded by the probe tables copied from the
  pinned mechanisms record.
- `scripts/hook-parity.py` and `scripts/lib/hook_parity.py` — the checker and its library.
- `scripts/tests/test_hook_parity.py` and `scripts/tests/fixtures/hook_parity/` — the tests and the
  one-row fixtures that prove each strict rule fires.
- `plugin/` — the gate shim (`agent-gates.ts`) that OpenCode loads: it forwards each tool, prompt,
  shell and idle event to `scripts/opencode-gate-bridge.py`, which answers allow or deny. The bridge
  asks three rules directly and runs Core's unchanged hook scripts for the other rows. The three are
  the production-edit gate, the canonical-checkout guard and the turn-end gate; they are asked through
  `scripts/opencode-rule.py`, and `scripts/opencode-rule-compare.py run` compares their answers with
  those of the hook files. A deny makes the shim throw, so the call is refused. The
  directory's `package.json` must carry both `main` and `exports`; with `main` alone OpenCode
  2.3.2 does not load the plugin and nothing is refused. Tests:
  `scripts/tests/test_opencode_gate_bridge.py`; live cases: `opencode-probe.py run --phase adapter`.
  Limits: a `shell` call run by the user or from the TUI (`!`) is not bound to an engine session,
  and Code Mode `execute` reaches no shell.

### What the shim refuses, and what it reports

- **Refusal and deny read differently.** A hook's deny reads `deny: <script> <reason>`; a refusal the bridge or
  the shim makes itself reads `refused: <class> <detail>`, the class one of `unclassified`, `argument`,
  `refused-tool`, `path-form`, `directory`, `project-config`, `config-dir`, `rows-snapshot`, `gate-setup`
  (`REFUSAL_CLASSES` in `scripts/lib/opencode_events.py`). Only a `deny:` reason is evidence that a denying row
  stopped a call; the adapter probe cases that rest on a denying row count nothing else.
- **Tool ids.** A tool id is judged as the Claude tool whose rows see it: a built-in through
  `BUILTIN_TOOLS` in `scripts/lib/opencode_events.py`, a plugin tool whose id is in `plugin_tools.ids` (the
  parity table, shipped empty, or the table-shaped `AGENT_GATE_EXTRA_ROWS` file), a tool of an MCP server the
  session's own config declares (`mcp` keys of the file `OPENCODE_CONFIG` names and of
  `OPENCODE_CONFIG_DIR/opencode.json`; the tool is `<server>_<tool>`). An id that fits both an MCP server
  and a plugin id is ambiguous and refused. Any other id is refused
  whatever rows exist, because the parity table has no matcherless PreToolUse row, and so is `patch`
  (below). Case A5 of the adapter probe phase re-checks the ids the pinned binary offers.
- **Rows snapshot.** The rows (Core table, layer roots, the extra-rows file) and the declared plugin tools are
  read once, at a session's first event, into `state/rows-snapshots/<session>.json`; the bridge's answer
  carries a `digest` of it and the shim sends it back as `rowsDigest` with every later event. A missing or
  different snapshot is refused (`refused: rows-snapshot`), as is a session with no id, so editing a rows file
  mid-session changes nothing for that session and a new process gets its own snapshot.
- **Project config.** OpenCode loads code from a project's own config (its `plugin` lists, `.opencode/plugin`)
  unless `OPENCODE_DISABLE_PROJECT_CONFIG=1` is set, and a session started without it, or with
  `OPENCODE_CONFIG_PROJECT_DISABLE`, is refused at `session.prompt` and `tool.execute.before`
  (`refused: project-config`). Probe A6 derives the routes from the pinned binary (the directory names its config
  discovery scans, the names its plugin loader lists, the config file names) and records each as `off`,
  `absent`, `unobserved` or `on`; one `on` stops the work (the gates cannot be secured), and
  `project_config_off` is true only when every member is `off` or `absent`.
- **Protected set.** A `write` or `edit` into, and a shell command whose write targets fall into, any of these is
  refused (`refused: config-dir`), since what is placed there loads into a later session or changes how the
  gates decide: the session's config directory (`OPENCODE_CONFIG_DIR`), the integration directory, the file
  `OPENCODE_CONFIG` names, the `AGENT_GATE_EXTRA_ROWS` file, the shim file and the directory it sits in, each
  row's script, **the whole repository the bridge runs from** (every module the bridge or a hook can import,
  and the parity table), the interpreter file the bridge runs with and the bridge script `AGENT_GATE_BRIDGE`
  names, the global plugin locations below, and `<session directory>/.claude/settings.json` and
  `settings.local.json` (the project settings the bridge reads as layer rows, as Claude Code does). Paths are
  compared as real paths and resolved from the environment the session really has, when the call is judged.
  A session whose own working tree is that repository therefore cannot write there; run the plugin from the
  canonical checkout. A recursive or whole-directory `cp` (`-r`, `-R`, `-a`, `-T`) or `mv` of a directory whose
  target is an ancestor of a protected path is refused too, since it merges into it; this reads the segment
  with the same lexer, no new command parser.
- **The code the bridge runs.** The shim resolves the interpreter once, at load: the name (`python3`, or
  `AGENT_GATE_PYTHON`) is searched on `PATH`, followed to its real file, and that absolute path is used for
  every call, so a later change of `PATH` or of a link does not redirect it. The bridge starts with `-I`
  (no `PYTHON*` variable, no user site, no script directory on `sys.path`) and appends its own directory to
  `sys.path` after the standard library. The hook scripts cannot take `-I`: it implies `-P`, and a hook
  imports `lib` from its own directory, so they start with `-E -s` (no `PYTHON*` variable, no user site).
  What a session can still write after this: the interpreter's own prefix (its standard library and
  `lib-dynload`), its system `site-packages` and any `.pth` file there, and the directories on `PATH` (for
  example `~/.local/bin`) from which the *next* session resolves its interpreter. The interpreter file itself
  is protected. Resolving to the real file drops a virtual environment (its `site-packages` is not used).
- **Shell write targets** (`lib/shell_write_scope.py`, shared with the Claude hooks' reading): the targets are
  found after a leading `cd`, `;`, `&&` and a `workdir`. Only an allowlist of variables is expanded, from the
  environment the session has (`HOME`, `USER`, `LOGNAME`, `TMPDIR`, the `XDG_*` directories, `OPENCODE_CONFIG`,
  `OPENCODE_CONFIG_DIR`, `AGENT_OPENCODE_HOME`), and `$PWD` is the directory the scan is in, never a value from
  the bridge's own environment; `$OLDPWD`, `~+`, `~-`, any other `$name`, and a name the command assigns itself
  stay unreadable. A target with an unreadable form, a `cd` to an unreadable place, a target (or `cd`) under
  `/proc` or `/dev/fd` (whose real path is the bridge's, not the shell's), or a command line that does not
  tokenize is refused (`refused: config-dir`, "cannot be shown to lie outside").
- **Global plugin locations.** Probe A6 `global_plugin_dirs` places a probe plugin (`plugin/` and `plugins/`,
  three forms) in each location OpenCode may load plugin code from, inside an isolated `HOME` and
  `XDG_CONFIG_HOME`, runs a session the way the adapter starts one (`OPENCODE_DISABLE_PROJECT_CONFIG=1`), and
  records each as `on`, `off`, `absent` or `unobserved`. Without `OPENCODE_CONFIG_DIR`, OpenCode 2.3.2 loaded
  plugins from `$XDG_CONFIG_HOME/opencode` even with project config switched off. In those runs, A6 recorded
  the `.agents` and `.claude` directories of
  the home, `$HOME/.config/opencode` beside another `XDG_CONFIG_HOME` and the directory above the binary **absent**,
  `/etc/opencode` **unobserved** (the probe cannot place a file there). The gate protects every location that is
  not `absent`, instead of requiring it to be off: `$XDG_CONFIG_HOME/opencode`, `$HOME/.config/opencode`,
  `/etc/opencode` (`global_config_locations` in `scripts/lib/opencode_events.py`). The case fails when a
  location recorded `on` or `unobserved` is not among the bridge's `global_config_locations` for the probe's
  isolated environment. The third run sets `OPENCODE_CONFIG_DIR`. The earlier record showed no loads there,
  but did not establish that its control plugin ran. A6 now requires exit 0 and a control-plugin observation
  in all three runs before it can pass. A plugin named by a package (not by a path) is not protected.
- **Open limits** (named, not fixed). The shell check reads the redirects and the write commands
  `bash_write_targets` parses (`cp`, `mv`, `tee`, `install`, `sed -i`, ...). It is a check on a class, not a
  list of forbidden words: **any program that writes by its own logic is outside it**. Examples, not a complete
  list: `perl -pi`, `truncate`, `git -C … checkout`, `find -exec`, a hard `ln`, a sourced or executed script,
  `patch` and `git apply` (only the directory they run in is read, not the files a diff names), an interpreter-inline write (`python3 -c`, `node -e`, `sh -c`, `bash -c`, `eval`), `CDPATH`,
  and the forms the Claude hooks also miss: `>|`, `dd of=`, `ln -s`, `tar -C`, `rsync`, `touch`, `mkdir`,
  `curl -o`, `unzip -d`, and the wrappers `command`, `env`, `sudo` and `xargs`. The Claude Code host has the same
  limit. A `mv` source and an `rm`, `unlink` or `rmdir` operand are not read as writes. Probe A6
  `config_dir_write_refused` checks the refusal with a live write, edit and shell redirect into the config
  directory and a write into the global one.
  Also not closed: the tool shell is assumed to be a fresh process for each call (no probe records this, so a
  variable set by one call and read by the next is not tracked); a link swapped between the check and the write
  (a race); a nested `opencode` started from the tool shell, which is the launcher stage's concern.
  **Known false refusals:** a write target built from a variable the same command assigns (`t=$(mktemp);
  echo > "$t"`, a loop variable) is refused as unreadable.
- **Arguments.** `ARGUMENT_CLASSES` classifies every argument of every enabled built-in tool as mapped to a
  named hook-input field, as a path (resolved, see below), or as irrelevant to every denying row, with a
  one-line reason; an argument that changes where or what a tool reads, writes or runs is never irrelevant.
  A call with an argument the table does not list is refused. A test fails when the recorded schemas carry a
  tool or argument the table does not classify, and case A5 fails live when the pinned binary's schemas differ
  from the recorded ones.
- **Paths.** OpenCode resolves a path argument of a tool call against the directory of the call's
  session, and the bridge reproduces exactly the forms probe A6 recorded (`path_forms`, one resolver in
  `resolve_path` and the same rule in the shim's `resolveForm`): an empty or absent path is the session
  directory; `~`, `~/` and `~/x` are the home directory; a leading `/` is absolute (`//x` is `/x`); `..`,
  `./` and every other form, `~user`, `$HOME`, `${HOME}` and `file://...` included, are taken as ordinary
  relative components under the session directory; a backslash is an ordinary filename character. Any other
  form (`~//x`, a value that is no string, a NUL byte) is refused, as is any relative path when no directory
  is known. The shim asks `ctx.session.get({sessionID})` for the session directory and caches only a
  successful answer; when it fails, every call of that session is refused (logged
  `session directory unknown`) and the setup directory is never used in its place, since under
  `opencode serve` one process holds sessions of several directories. The bridge refuses a before-event that
  names no directory for the same reason, and no hook runs in the bridge's own cwd. A shell call's `workdir`
  is resolved with the same resolver and handed to the hooks as Claude's payload `cwd`. Setup without an
  absolute `ctx.location.directory` fails the marker.
- **Patch.** The `patch` tool cannot be switched off alone: probe A5 `switch_off` records that the
  permission actions `patch` and `apply_patch`, a legacy `permission` key and an agent's
  `tools: {patch: false}` remove nothing, while the action `edit` and a top-level `tools: {patch: false}`
  remove `edit`, `write` and `patch` together for every family. The bridge does not imitate how OpenCode
  applies a patch (the earlier reader and applier differed from it in details); it refuses every `patch`
  call before any row runs (`REFUSED_TOOLS`, A1 `root:patch`), permanently — the gpt family is not offered
  `patch` as its only editor instead, the plugin offers every family a gated `agent_edit`/`agent_write`
  tool pair (`EDITOR_TOOLS`) through `tool.transform`, judged by the same rows as the built-in `edit`/`write`
  calls they are mapped to. `patch` stays refused regardless. For `edit` and `agent_edit` alike, the bridge
  reads the target file to check that `oldString` matches. It does not copy the file contents it read into
  the shadow transcript; the edit arguments supplied by the model are still part of the call. Being judged is
  not being offered: `scripts/lib/opencode_spawn.py`'s `permission_config()` must give every `edit`-action
  permission entry a twin for each `EDITOR_TOOLS` id (`_with_editor_twins`), or OpenCode's own tool-gating
  never lists `agent_edit`/`agent_write` for a spawned child at all, whatever the bridge would have judged
  (probe A8). `editor_twin_problems()` checks the twin holds not just by key but by the gate's own
  last-match-wins order, since a wildcard entry interleaved between an `edit` entry and its twin can
  otherwise resolve the two to opposite verdicts.
- **Assistant text.** The shim forwards the text an assistant message ended with (`session.text.ended`) to the
  bridge, which appends it to the shadow transcript as an assistant text record (once for a message id and
  part ordinal) and to the record of the turn that the turn-end rule is asked about; no row runs for it. The
  text, the session's `session.created` / `session.deleted` and the
  refusals below are forwarded one after another per session, in the order they arrived, and the hooks that
  decide (`tool.execute.before`, `session.prompt`, `experimental.idle`) wait for that chain first, so a gate
  that asks what was said (plan delivery, turn end) finds what was said before the call or turn end it
  decides. Case A7 of the adapter probe phase observes that order and nothing about refusals: a stand-in
  `PreToolUse` row for the question tool and a `Stop` row record the texts the transcript holds when they run,
  and no call is refused. A turn end no `Stop` row holds appends a turn boundary after the rows ran: OpenCode continues a
  session after a background shell or an answered form without a prompt, and a gate counts a text as delivered
  only when it closes a finished turn. A call the shim refuses itself (setup, project config, denied tool, unknown directory, grep path),
  or whose verdict failed, is sent to the bridge as `tool.refused`, which makes sure the transcript holds that
  call with an empty input: a text before a refused call is then not the text a turn ended with. A refused
  call carries `refused: true`, so the turn-end guardians do not count a refused question as an ask. It is
  also taken out of the record of the turn, so the turn-end rule does not count it either.
- **The idle hook reads the session before it asks for a verdict.** Under `opencode serve` 2.3.2, a live
  session (ten runs, A7's observation report) shows `ctx.session.context` at idle-hook entry already holding
  the turn's final text 11-31 ms before the subscription delivers that same text's `session.text.ended` — so
  waiting only on the chain above can still decide the turn-end verdict on a transcript the subscription has
  not caught up to yet. The idle hook reads the session itself first and forwards the assistant text parts the
  bridge has not yet accepted through the same chained forward the subscription uses (each forward starts a
  bridge process, so past texts are not resent at every turn end); the bridge's existing de-duplication by
  message id and part ordinal keeps a text that is still in flight and reaches it twice recorded once. A failed or timed-out read is
  logged (`idle-source-read`, `ok: false`) and changes nothing else — the hook falls through to waiting on the
  subscription's own forward exactly as before.
- **Grep.** The credential check compares real paths (symlinks resolved on both sides, a tail that does
  not exist yet kept), against the session directory above.
  A result is filtered per file block; when the search root holds a credential path and the text is not
  the recognised `Found N matches` shape (the exact `No matches found` of a search with no hit passes), the
  whole text is withheld. Every field of the result is filtered or, under such a root, emptied whatever its
  type (string, object, array, a non-array `content`, any part field other than `type`); what OpenCode 2.3.2
  sends to the model is `content[].text`. Facts (probe A6 `search_and_output`): grep does not follow
  symlinks below its root (a word held only behind a directory link and a file link is "No matches found"),
  so a link to a credential file under a searched root is not read by grep; a long shell output is cut in the text a plugin sees and its full text saved to
  `xdg/data/opencode/shell/<project>/sh_*.out`; the unfiltered grep text a tool produced is stored in
  `opencode.db` before `tool.execute.after` runs. Those two stores hold text the filter cannot reach: the
  stages 9/10 must keep them out of the model's reach (a documented limit of this shim, not closed here).
- **Launcher duty.** The setup marker is only ever overwritten; the launcher (stages 9/10) deletes the one of an
  earlier launch before it starts OpenCode.
- **Setup.** OpenCode skips, silently, a plugin whose setup throws, so setup does not throw. When
  `AGENT_GATE_SETUP_MARKER` names a file, the shim writes `{"status": "ok" | "failed", "failures": [...]}`
  to it once setup ran; a launcher (the stage-9/10 preflight) treats a missing marker or `failed` as an
  unusable gate. A failed bridge leaves hooks that refuse every tool call; a `shell.create.before` that
  cannot register fails the marker and refuses `shell`. An unwritable `AGENT_GATE_LOG` is ignored.
- **Unreadable input to a denying hook.** A denying hook that allows because it could not read the call
  turns a refusal into a pass. [docs/operations/hook-unparsable-input-inventory.toml](../../docs/operations/hook-unparsable-input-inventory.toml)
  names every such branch of every PreToolUse/PermissionRequest hook the installer wires. Two hooks,
  `hook-guard-canon-readonly.py` and `hook-guard-permission-surface.py`, now deny a call whose required
  argument (`command`, `file_path`, `notebook_path`, `old_string`/`new_string`, `content`, `edits`) is
  absent, of the wrong type or a relative file path; the tests in `scripts/tests/test_hook_unparsable_input_contract.py` keep the verdicts
  on recorded Claude payloads equal to those of the stage-6 start ref. Every other row is left as it is,
  with its reason: a branch Claude can reach (an unparsable shell string, an `old_string` not found) keeps
  its allow, since a refusal there would change a Claude verdict; a branch fed by a tool argument and
  unreachable from Claude carries a `bridge_call` that the bridge refuses before any row runs.
  Not established: whether Claude Code rejects a relative `file_path` before its hooks run.
- **Parity with Claude's hook protocol, on purpose.** A hook that times out or exits with a code other than
  0 or 2 allows the call, and a bridge failure on the turn-end event ends the turn.

## Row format

| Key | Meaning |
|---|---|
| `script`, `event`, `matcher`, `args`, `timeout_s` | The hook as the layer wires it; the table must equal the wiring, timeout included. |
| `difficulty` | Required, non-empty: what goes wrong on the host if this hook is lost. |
| `opencode` | The OpenCode mechanism that carries the hook (`tool.execute.before`, `tool.execute.after`, `session.prompt`, `session.created`, `session.deleted`, `experimental.idle`, `permission.evaluate`, `child-session idle`) or `none`. |
| `paths` | The probe path ids the mechanism covers. |
| `gaps` | A path the row does not cover: `{ "<id>" = "switched_off:<setting>" }`. Never accepted for `child-run`; `K7` is never accepted. |
| `exempt` | `{ reason, covers_gap }`, only on a non-denying row. |

The class is computed from the event, never declared: only `PreToolUse` and `PermissionRequest`
can refuse a tool call, so only those rows are *denying*. A row for `hook-term-neutrality.py` is
denying although the hook only warns, because its event can refuse.

The record names mechanisms by Claude-style labels; `LABEL_OF` in `scripts/lib/hook_parity.py` is the
one map to the names a row uses (`PreToolUse` = `tool.execute.before`, `PostToolUse` =
`tool.execute.after`, `UserPromptSubmit` = `session.prompt`, `SessionStart` = `session.created`,
`SessionEnd` = `session.deleted`, `Stop` = `experimental.idle`).

`Stop` rows are carried by `experimental.idle`. The plugin shim must bound the continues a blocking
Stop hook can force; the shim is a later stage and sets that bound, because the pinned record
(case E6) shows the host itself has no guard against an unbounded idle loop.

## Checks

```
python3 scripts/hook-parity.py check --layer core            # plain rules C20-C25
python3 scripts/hook-parity.py check --layer core --strict   # plus S1-S4
python3 scripts/hook-parity.py check --layer-root DIR        # another layer: DIR/hook-parity.toml
python3 scripts/hook-parity.py start-notice ROOT...          # the lines shown at session start
```

Plain: C20 rows equal the layer's wiring; C21 `difficulty` present; C22 a layer root has a table
file; C23 an `exempt` entry has `reason` and `covers_gap` and is not on a denying row; C24 the
mechanism is a known one; C25 every listed path is a probe path.

Strict (all gated by `STRICT_DENYING_ROW_RULES`):

- S1 a denying row is exempt or mapped to `none`;
- S2 a denying row misses a probe path with no `switched_off:` gap, or claims a path its mechanism did
  not refuse;
- S3 the mechanism is not in the record with `fired` true (a denying row also needs `can_refuse`);
- S4 a non-denying row is mapped to `none` without `exempt`, or a `PostToolUse` row misses an executed
  path or lists one its mechanism did not fire on.

If a denying row cannot be mapped to a mechanism the record proves, do not weaken the check or
exempt the row: stop and report it with the record path (stopping rule K7).

## Installing and launching the OpenCode host

Difficulty removed: the gate shim, the generated instruction view and the provider must reach a session
without touching the user's own OpenCode setup, so a plain `opencode` stays what the user made it.

- **Installer** — `scripts/install-opencode-host.sh install|remove [--integration-dir DIR] [--layer-root DIR]...`.
  The integration directory is `DIR`, else `$AGENT_OPENCODE_HOME`, else `opencode` under the agent home.
  Install writes only there (marker `.agent-opencode-integration`, a copy of `plugin/` as `agent-gates/`, the view
  `config-dir/`, `config-dir.layers.json`); remove deletes only a directory that carries the marker. It never
  reads or writes the user's OpenCode config, the Claude settings or a repository. It refuses (exit 2) a
  directory that is a symlink, `/`, `$HOME`, the agent home, the repository or an ancestor of either, and an
  existing non-empty directory that carries no marker.
- **Launch command** — `scripts/opencode-launchers.sh` defines `opencode_launch [--serve [--connection-file PATH]]
  [opencode args]` and `opencode_env_export` (the `unset` / `export` lines for the current shell); both run
  `scripts/lib/opencode_launch.py`. The launch refuses unless the binary is the pinned version, the integration
  is installed, the adapter probe record is passing (waived inside a probe run root), a provider is
  configured and the credential resolves. The session runs under an isolated environment: XDG roots inside the
  integration directory, `OPENCODE_CONFIG` (a 0600 file generated from `config.template.json` plus the provider
  block), `OPENCODE_CONFIG_DIR` (the view), `OPENCODE_DISABLE_PROJECT_CONFIG`, `OPENCODE_CONFIG_CONTENT` (the
  `agent-single-call` definition, deny-all), `AGENTCTL_RUNTIME_HOST=opencode`, `AGENTCTL_LAUNCH_STATE_HOME` (the
  state home the launching process had, kept when already set; a spawned child gets it too, and the engine puts
  its evidence dir under it, since `XDG_STATE_HOME` of the session lies in the integration directory);
  `CLAUDE_CODE_SESSION_ID` and
  `AGENTCTL_HARNESS_SESSION_ID` are dropped, so `claude` is never involved. `--serve` runs `opencode serve` on a
  free loopback port with a generated password and writes `{host, port, password}` to a 0600 connection file
  (default `<integration>/state/connection.<pid>.json`, the path printed to standard error), removed on exit and on
  SIGTERM, SIGINT, SIGHUP and SIGQUIT (the server is stopped with it); the password is redacted from the output.
  When no `opencode-provider` is set the launch reads the `provider` block of the user's OpenCode config; if that
  block holds an API key by value the launch refuses and names `opencode-credential-env` /
  `opencode-credential-file` instead, so no key value is copied into a generated file. The check reads only
  `apiKey` / `api_key`: a secret written literally into a provider's `headers` (or any other field) is **not**
  detected and is copied into the generated config; keep such a value out of `headers` and name it by
  `{env:NAME}` or `{file:PATH}`.
- **Instruction view** — `scripts/opencode-view.py build|check|manifest [--integration-dir DIR] [--layer-root DIR]...`
  generates `config-dir/` from the agent home and each layer root: `AGENTS.md` (each layer's `CLAUDE.md` with
  `@path` imports inlined, plus its `agent-memory/MEMORY.md`), `skills/` and `agents/` (description and
  `mode: subagent`). A skill is a directory holding a `SKILL.md` at any depth below `skills/` (so
  `skills/specializations/<role>` is one) and is named by its path; a later layer's skill replaces the earlier
  one only when it is the same directory. The other files below `skills/` that sit in no skill directory
  (`skills/specializations/_shared/marker-protocol.md`, which each specialist's `SKILL.md` links to) are copied
  with their path; a later layer's file of the same path replaces the earlier one. `build` records the layer roots in `config-dir.layers.json`, which
  `check` and `manifest` read when given no `--layer-root`. `manifest` prints one member per source file
  (`kind`, `layer`, `name`, `source`, `view`), which the adapter case A3 iterates. The view lives in the
  integration directory and is never tracked; `check` exits 1 on a missing, extra or changed file.
- **Credential convention** — `scripts/lib/opencode_host_config.py`: each setting (`opencode-provider`,
  `opencode-model-low|medium|high`, `opencode-credential-env`, `opencode-credential-file`) is read from its
  environment variable (`AGENT_OPENCODE_PROVIDER` as JSON, `AGENT_OPENCODE_MODEL_<TIER>`,
  `AGENT_OPENCODE_CREDENTIAL_ENV`), then from `opencode.local.toml` under the agent home, and nowhere else;
  `opencode-credential-file` is read from the file only, because the gates deny the paths the file names. The
  key is named by a variable or kept in a 0600 file and is never written into a generated config.
  Without an `opencode-provider`, the provider block of the user's own OpenCode config is used, read only.
- **Takeover** — `scripts/agentctl/runtime_host.py`: on a state that records at least one root session by id, a
  root session id it has not seen, from a process that is no spawned child (`AGENT_RECURSION_DEPTH` 0 or unset,
  no `AGENTCTL_OWN_SESSION`), with an explicit host, or with `AGENTCTL_RUNTIME_HOST=opencode` /
  `CLAUDE_CODE_SESSION_ID` naming the other host, rebinds the task to that host and appends a `host_binds` entry
  (at `classify`, and on the first state-saving verb of the new root). The ambient signal alone takes a task over
  only when the bound host was itself the ambient one at its bind: each entry records `ambient_host` (what its
  root's own process named), and a host chosen explicitly against the root's harness (a Claude root bound with
  `--host cursor`) changes only by an explicit host of a new root. An entry written before `ambient_host` existed
  reads as not ambient, so a signal never flips such a binding either. The same root session contradicting its
  host stays refused, and a state with no recorded root id (bound before `host_binds`, or without a harness id)
  keeps the sticky refusal.
  `agent-report.py host-comparison` reads such a task as `mixed`.

Tests: `scripts/tests/test_opencode_install.py`, `test_opencode_view.py`, `test_opencode_credentials.py`,
`test_host_takeover.py` over the scratch world `scripts/tests/opencode_launch_world.py`; live cases A3, A3b and
A3d of the adapter probe phase. `test_preflight_against_per_machine_provider` (marker `opencode_credential`) runs
only with `AGENT_OPENCODE_CREDENTIAL_TESTS=1`: it reads this machine's real provider settings (and prints no value).

## Cost, tokens and models of an OpenCode run, and what is open on the host

An OpenCode run that reports no cost (a proxied model reports zero) must not read as a task that cost
nothing. `scripts/lib/opencode_cost.py` is the one reader of the OpenCode store (`opencode/opencode.db`, table
`session_v2`, with assistant messages in `session_message`) and gives tokens, cost and the ordered models of a
session. Four writers take their usage from it: the single-call ledger (`host_llm`), the spawn-cost log
(`spawn-specialist.py`), the quality row `resolve` writes, and the root's row in the telemetry record
(`sessions.cost_usd`, `tokens`, `models`; migration `013_session_cost.sql`).

- The store is the integration's own: `data/opencode/opencode.db` under the integration directory
  (`AGENT_OPENCODE_HOME`, else `opencode/` in the agent home), where an OpenCode root and its spawns write. A
  row writer never reads the caller's `XDG_DATA_HOME`, so the user's plain OpenCode store is not opened by them,
  and the reader opens the store read-only. The single-call ledger reads the single-call store (the data home of
  `opencode_env.run_kwargs()`).
- A store the reader does not recognise (a table without a column it needs) is unknown, not an error: the row is
  still written, with `cost_usd` null.
- A telemetry sync that reads an unknown figure leaves the `cost_usd`, `tokens` and `models` the row already
  holds; only a known figure replaces them.

- A value the store does not give is `UNKNOWN_COST` (None), never 0. A zero or absent cost of a proxied model stays
  unknown unless the machine prices the model: `opencode-prices.toml` beside the agent home's other per-machine
  files, `[models."<id>"]` rows with `input_per_mtok`, `output_per_mtok`, `cache_read_per_mtok`,
  `cache_write_per_mtok` (USD per million tokens).
- A root's session row leaves out its child sessions, so a root's figures are the sum over the root and every
  session linked to it by `parent_id`. A root's OpenCode session ids come from the engine session binding
  files, ordered as the state's `host_binds` list them. A spawned specialist is a separate process with its own
  session and spawn row; it is not summed into the root. A spawn row is filled only when exactly one OpenCode
  session drove the child's engine session and not its spawner's.
- What the store holds is what the pinned mechanisms record's case P6 lists as confirmed. Each item of its
  `missing` list (`store`, `schema`, `tokens`, `per-message-model`, `child-session`) nulls the fields that rest on it.
  Without that record (none pinned, or it does not match the pin) every item counts as missing and every figure is
  unknown. A token column that is NULL makes that one token field unknown.
- The layout of `session_message` is not confirmed by the P6 record: P6 read the per-message models over
  OpenCode's serve HTTP API, not from SQLite. The reader reads models from that table when it exists and gives
  `models` unknown when it does not; the layout it expects comes from a probe database, not from P6.
- What `total_cost_usd` and `root_cost_usd` of a quality row hold, per host. On every host `total_cost_usd` is the
  priced spawns' total (None when a spawn is unpriced). On an OpenCode root's row `root_cost_usd` is the root's own
  cost (its session and the sessions linked to it); a Claude row has no such key, its root's cost is not recorded.
  `host-comparison` adds the same two parts for the host that has both (root plus spawns) and takes the spawns
  alone for a Claude row, so a Claude task is compared on its spawns only; an unknown part makes the whole task's
  cost unknown, not partial.
- The effort ledger (`scripts/agentctl/effort.py`: `refresh_spend`, `refresh_subtree_spend`, the row booking) skips
  a spawn row whose `cost_usd` is not a number. A spawn of an OpenCode child with an unknown cost therefore adds
  nothing to a task's booked spend, so the spend scale of the effort trigger reads low by that spawn. The effort
  output does not yet say on how many rows spend is unknown: showing it needs a field on the session state and a
  change to `state.py` and `cli_common.py`, which the adapter phase pins by hash.

A difficulty record carries `host`, the coordination host of the session when the record was opened (None on an
older record). `agent-report.py opencode-defects [--json] [--layer-root DIR]...` lists in full the open
difficulty records with host opencode, every parity exemption of Core's table and of each given layer's
`hook-parity.toml` (layer, reason, the gap it covers), and every `refused` row of the single-call ledger and the
spawn-cost log (site, reason, time).

Tests: `scripts/tests/test_opencode_cost.py` (the store is built from `fixtures/opencode_defects/p6_evidence.json`,
an extract of the P6 evidence the pin names) and `test_opencode_defects.py` (refusal rows in the same directory are
rows the real writers produced).

## Refreshing the table

1. Run the probe against the installed binary and pin the passing mechanisms record
   (`scripts/opencode_probe/`, `pin.toml` `last_pass.mechanisms`).
2. Replace the `probe_paths` / `probe_mechanisms` blocks with `python3 scripts/hook-parity.py probe-header`.
3. Add or remove rows to match the installer; run `check --layer core --strict` and the tests.

`test_probe_paths_match_record` fails when the header differs from the pinned record.

## Other layers

A layer keeps `hook-parity.toml` beside its settings file (the storage directory its settings link
resolves to). `start-notice` names layers without a table, layers whose table fails `--strict`,
exempt rows, and hooks in the agent home's `settings.json` that no layer's table carries.
