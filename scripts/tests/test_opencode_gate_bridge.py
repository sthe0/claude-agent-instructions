"""Gate adapter: the OpenCode plugin shim, the bridge to Core's unchanged hook scripts, the shadow
transcript, and the adapter probe phase (A1, A2, A4, A5, A6). Nothing here reaches a model or a live OpenCode
process: the shim runs under a plain Node driver against a fake plugin context, and the bridge runs
as a subprocess over recorded event payloads (``tests/fixtures/opencode_events``)."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

from lib import engine_session_binding, hook_parity, opencode_launch, opencode_spawn, opencode_events as oe  # noqa: E402

BRIDGE = SCRIPTS / "opencode-gate-bridge.py"
SHIM_DIR = REPO / "integrations" / "opencode" / "plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_events"
START_REF = "refs/cognition-opencode/stage-6-start"
DONE_REF = "refs/cognition-opencode/stage-6-done"
STATE_TOKEN = "@STATE@"
NODE = shutil.which("node")

RECORDER = (
    "import os, sys\n"
    "with open(os.environ['RECORD_FILE'], 'a') as out:\n"
    "    out.write(sys.stdin.read().replace('\\n', ' ') + '\\n')\n"
)
DENIER = "import sys\nprint('extra-deny', file=sys.stderr)\nsys.exit(2)\n"
BLOCKER = "import json\nprint(json.dumps({'decision': 'block', 'reason': 'hold-reason'}))\n"

DRIVER = r"""
import fs from "node:fs";
const [shim, scenarioFile] = process.argv.slice(2);
const scenario = JSON.parse(fs.readFileSync(scenarioFile, "utf8"));
process.chdir(scenario.cwd);
const mod = await import(shim);
const hooks = {};
const synthetic = [];
const pulls = [];
const sessionGets = [];
const failing = new Set(scenario.failing || []);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const getDelays = scenario.sessionGetDelays || [];
let getCalls = 0;
const contextDelays = scenario.sessionContextDelays || [];
let contextCalls = 0;
const sessionContexts = [];
const register = (kind, name, fn) => {
  if (failing.has(kind + "." + name)) throw new Error("registration refused: " + kind + "." + name);
  hooks[kind + "." + name] = fn;
};
// Mirrors the live-grounded shape of OpenCode 2.3.2's own tool.transform registry (probe A8,
// transform-tools-shape): {list, get, namespace, add, update, remove}, not an array.
const registeredTools = [];
const toolRegistry = {
  list: () => registeredTools.map((t) => t.name),
  get: (name) => registeredTools.find((t) => t.name === name),
  namespace: () => toolRegistry,
  add: (def) => { registeredTools.push(def); },
  update: (def) => { const i = registeredTools.findIndex((t) => t.name === def.name); if (i >= 0) registeredTools[i] = def; },
  remove: (name) => { const i = registeredTools.findIndex((t) => t.name === name); if (i >= 0) registeredTools.splice(i, 1); },
};
const ctx = {
  tool: {
    hook: (name, fn) => register("tool", name, fn),
    transform: (fn) => {
      if (failing.has("tool.transform")) throw new Error("registration refused: tool.transform");
      fn(toolRegistry);
    },
  },
  session: {
    hook: (name, fn) => register("session", name, fn),
    synthetic: async (arg) => { synthetic.push(arg); },
    get: scenario.noSessionGet ? undefined : async (arg) => {
      sessionGets.push(arg);
      await sleep(getDelays[getCalls++] || 0);
      if (scenario.sessionGetThrows) throw new Error("session.get refused");
      const directory = scenario.sessions ? scenario.sessions[arg.sessionID] : scenario.defaultDirectory;
      return directory === undefined ? {} : { location: { directory } };
    },
    context: scenario.noSessionContext ? undefined : async (arg) => {
      sessionContexts.push(arg);
      await sleep(contextDelays[contextCalls++] || 0);
      if (scenario.sessionContextThrows) throw new Error("session.context refused");
      return (scenario.sessionContext && scenario.sessionContext[arg.sessionID]) || [];
    },
  },
  shell: { hook: (name, fn) => register("shell", name, fn) },
  event: { subscribe: (fn) => {
    if (!scenario.iterator) { hooks.event = fn; return null; }
    const queued = [];
    const waiting = [];
    const started = Date.now();
    const handed = (event) => { pulls.push(Date.now() - started); return { value: event, done: false }; };
    hooks.event = async (event) => { waiting.length ? waiting.shift()(handed(event)) : queued.push(event); };
    return { [Symbol.asyncIterator]: () => ({
      next: () => (queued.length ? Promise.resolve(handed(queued.shift())) : new Promise((wake) => waiting.push(wake))),
    }) };
  } },
};
if (scenario.location) ctx.location = { directory: scenario.location };
let setupThrew = null;
try { mod.default.setup(ctx); } catch (error) { setupThrew = String(error.message); }
const results = [];
const unawaited = [];
for (const step of scenario.steps) {
  let threw = null;
  if (step.nowait) {
    unawaited.push(Promise.resolve(hooks[step.hook](step.input)).catch(() => {}));
    await sleep(step.settleMs || 0);
    results.push({ threw, input: step.input });
    continue;
  }
  try { await hooks[step.hook](step.input); } catch (error) { threw = String(error.message); }
  results.push({ threw, input: step.input });
}
await Promise.all(unawaited);
console.log(JSON.stringify({ results, synthetic, sessionGets, sessionContexts, hooks: Object.keys(hooks), setupThrew,
                             pulls, tools: registeredTools.map((t) => t.name) }));
"""


def _env(tmp_path, **more):
    """A session's environment, carrying ``OPENCODE_CONFIG`` the way production always does: by default, a
    real root launch's own fixed path (``opencode_launch.launch_config_file``, under whichever
    ``AGENT_OPENCODE_HOME`` ``more`` declares) — no file need exist there, since ``is_root_launch`` only
    compares the path. A caller that passes its own ``OPENCODE_CONFIG`` (a child's config, written to its own
    path) keeps it unchanged."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_OWN_SESSION", "AGENTCTL_HARNESS_SESSION_ID",
                        "AGENTCTL_RUNTIME_HOST", "AGENT_GATE_EXTRA_ROWS", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR",
                        "OPENCODE_CONFIG_PROJECT_DISABLE", "CLAUDE_AGENT_HOME", "PROBE_INERT")}
    (tmp_path / "home").mkdir(exist_ok=True)
    integration = more.get("AGENT_OPENCODE_HOME", str(tmp_path / "oc"))
    env.update(CLAUDE_CONFIG_DIR=str(tmp_path / "home"), AGENT_OPENCODE_HOME=str(tmp_path / "oc"),
               **oe.PROJECT_CONFIG_OFF)
    if oe.OPENCODE_CONFIG_ENV not in more:
        env[oe.OPENCODE_CONFIG_ENV] = str(opencode_launch.launch_config_file(Path(integration)))
    env.update(more)
    return env


def _mcp_config(tmp_path, servers):
    """The session's own OpenCode config, declaring ``servers`` under ``mcp`` (where the bridge reads the MCP
    server names a tool id may carry), as an environment for ``_bridge`` and ``_shim``."""
    config = tmp_path / "session-config.json"
    config.write_text(json.dumps({"mcp": {name: {"type": "local", "command": ["true"]} for name in servers}}),
                      encoding="utf-8")
    return {oe.OPENCODE_CONFIG_ENV: str(config)}


def _script(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _rows(tmp_path, rows, plugin_tools=()):
    out = []
    if plugin_tools:
        out += ["[plugin_tools]", f"ids = {json.dumps(list(plugin_tools))}", ""]
    for row in rows:
        out.append("[[row]]")
        out += [f"{key} = {json.dumps(value)}" for key, value in row.items()]
        out.append("")
    path = tmp_path / "extra-rows.toml"
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def _fixture(tmp_path, name):
    text = (FIXTURES / name).read_text(encoding="utf-8").replace(STATE_TOKEN, str(tmp_path / "state"))
    return {"cwd": str(tmp_path), **json.loads(text)}


def _bridge(tmp_path, args, stdin=None, **more):
    return subprocess.run([sys.executable, str(BRIDGE), *args], input=stdin, capture_output=True, text=True,
                          env=_env(tmp_path, **more), cwd=tmp_path, timeout=300)


def _recorded(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _record_rows(tmp_path, event, matcher=None):
    recorder = _script(tmp_path, "recorder.py", RECORDER)
    row = {"event": event, "script": str(recorder), "timeout_s": 20}
    if matcher:
        row["matcher"] = matcher
    return row, tmp_path / "recorded.jsonl"


def _event(tmp_path, name, data, rows, servers=(), plugin_tools=(), **more):
    rows_file = _rows(tmp_path, rows, plugin_tools)
    data = {"cwd": str(tmp_path), **data}
    if servers:
        more = {**_mcp_config(tmp_path, servers), **more}
    return _bridge(tmp_path, ["event", name], json.dumps(data), AGENT_GATE_EXTRA_ROWS=str(rows_file),
                   RECORD_FILE=str(tmp_path / "recorded.jsonl"), **more)


DEFAULT = object()


def _shim(tmp_path, steps, location=DEFAULT, failing=(), cwd=None, sessions=None, no_session_get=False,
          session_get_throws=False, session_get_delays=(), iterator=False, session_context=None,
          no_session_context=False, session_context_throws=False, session_context_delays=(), **more):
    if NODE is None:
        pytest.skip("node is not installed; the shim is driven by a plain Node runtime")
    shim = tmp_path / "agent-gates.mjs"
    shim.write_text((SHIM_DIR / "agent-gates.ts").read_text(encoding="utf-8"), encoding="utf-8")
    driver = _script(tmp_path, "driver.mjs", DRIVER)
    if location is DEFAULT:
        location = str(tmp_path.resolve())
    scenario = _script(tmp_path, "scenario.json", json.dumps({
        "cwd": str(cwd or tmp_path), "steps": steps, "location": location, "failing": list(failing),
        "sessions": sessions, "defaultDirectory": str(tmp_path.resolve()), "noSessionGet": no_session_get,
        "sessionGetThrows": session_get_throws, "sessionGetDelays": list(session_get_delays),
        "iterator": iterator, "sessionContext": session_context, "noSessionContext": no_session_context,
        "sessionContextThrows": session_context_throws, "sessionContextDelays": list(session_context_delays)}))
    env = _env(tmp_path, **{"AGENT_GATE_BRIDGE": str(BRIDGE), "AGENT_GATE_PYTHON": sys.executable,
                            "AGENT_GATE_LOG": str(tmp_path / "gates.log"),
                            "AGENT_GATE_SETUP_MARKER": str(tmp_path / "setup.marker"), **more})
    proc = subprocess.run([NODE, str(driver), str(shim), str(scenario)], capture_output=True, text=True,
                          env=env, cwd=tmp_path, timeout=600)
    assert proc.returncode == 0, proc.stderr[-800:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _gate_log(tmp_path):
    path = tmp_path / "gates.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _table():
    return hook_parity.load_table(hook_parity.CORE_TABLE)


# --- rows, decisions and the replay CLI -------------------------------------------------------------

def test_combine_any_deny_wins():
    decisions = [oe.Decision(context=["a"]), oe.Decision(True, "first", "s1", ["b"]),
                 oe.Decision(True, "second", "s2"), oe.Decision(context=["c"])]
    chosen = oe.combine(decisions)
    assert (chosen.deny, chosen.reason, chosen.script) == (True, "first", "s1")
    assert chosen.context == ["a", "b", "c"]
    assert not oe.combine([oe.Decision(), oe.Decision()]).deny


def test_deny_wins_and_idle_cap_defined_once():
    source = (SCRIPTS / "lib" / "opencode_events.py").read_text(encoding="utf-8")
    assert len(re.findall(r"^DENY_WINS = ", source, re.M)) == 1
    assert len(re.findall(r"^IDLE_MAX_CONTINUES = ", source, re.M)) == 1
    assert oe.DENY_WINS is True and oe.IDLE_MAX_CONTINUES == 5
    assert "IDLE_MAX_CONTINUES" not in (SHIM_DIR / "agent-gates.ts").read_text(encoding="utf-8").replace(
        'bridgeValue("idle-cap")', "")


REPLAY_CASES = [
    ("shell_before.json", "tool.execute.before", "PreToolUse", "Bash"),
    ("write_before.json", "tool.execute.before", "PreToolUse", "Write"),
    ("read_before.json", "tool.execute.before", "PreToolUse", "Read"),
    ("grep_before.json", "tool.execute.before", "PreToolUse", "Grep"),
    ("inner_tool_before.json", "tool.execute.before", "PreToolUse", "mcp__probecm__touch"),
    ("prompt.json", "session.prompt", "UserPromptSubmit", None),
    ("question_before.json", "tool.execute.before", "PreToolUse", "AskUserQuestion"),
    ("question_after.json", "tool.execute.after", "PostToolUse", "AskUserQuestion"),
]


@pytest.mark.parametrize("name,event,hook_event,tool_name", REPLAY_CASES)
def test_replay_recorded_payload_reaches_rows_in_claude_shape(tmp_path, name, event, hook_event, tool_name):
    data = _fixture(tmp_path, name)
    payload_file = _script(tmp_path, "payload.json", json.dumps(data))
    row, recorded = _record_rows(tmp_path, hook_event)
    rows_file = _rows(tmp_path, [row], plugin_tools=["probe_tool"])
    proc = _bridge(tmp_path, ["replay", "--event", event, "--payload", str(payload_file)],
                   AGENT_GATE_EXTRA_ROWS=str(rows_file), RECORD_FILE=str(recorded),
                   **_mcp_config(tmp_path, ["probecm", "probesrv"]))
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    (payload,) = _recorded(recorded)
    assert payload["hook_event_name"] == hook_event
    assert payload["session_id"] == data["sessionID"]
    if event == "session.prompt":
        assert payload["prompt"] == data["prompt"]["text"] and payload["prompt"]
        return
    assert payload["tool_name"] == tool_name and payload["tool_use_id"] == data["id"]
    args = data["input"]
    if tool_name == "Bash":
        assert payload["tool_input"] == {"command": args["command"]}
    elif tool_name in ("Write", "Read"):
        assert payload["tool_input"]["file_path"] == args["path"]
    elif tool_name == "Grep":
        assert payload["tool_input"] == {"pattern": args["pattern"], "path": args.get("path")}
    elif tool_name == "AskUserQuestion" and event == "tool.execute.after":
        assert payload["tool_response"]["answers"] == {"Pick one": "alpha"}
    elif tool_name == "AskUserQuestion":
        assert payload["tool_input"]["questions"] == args["questions"]


def test_replay_cli_exit_codes(tmp_path):
    shell = _script(tmp_path, "shell.json", json.dumps(_fixture(tmp_path, "shell_before.json")))
    denier = _script(tmp_path, "deny_row.py", DENIER)
    row = {"event": "PreToolUse", "matcher": "Bash", "script": str(denier), "timeout_s": 20}

    denied = _bridge(tmp_path, ["replay", "--event", "tool.execute.before", "--payload", str(shell)],
                     AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])))
    assert denied.returncode == 1 and denied.stdout.startswith("deny: ") and "extra-deny" in denied.stdout

    prompt = _script(tmp_path, "prompt.json", json.dumps(_fixture(tmp_path, "prompt.json")))
    allowed = _bridge(tmp_path, ["replay", "--event", "session.prompt", "--payload", str(prompt)])
    assert allowed.returncode == 0 and allowed.stdout == ""

    missing = str(tmp_path / "no-such-script.py")
    gone = _bridge(tmp_path, ["replay", "--event", "tool.execute.before", "--payload", str(shell)],
                   AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [{**row, "script": missing}])))
    assert gone.returncode == 2 and gone.stdout.strip() == f"missing-script: {missing}"


def test_replay_synthetic_unresolvable_bash_fixture_is_marked(tmp_path):
    fixture = json.loads((FIXTURES / "bash_unresolvable.json").read_text(encoding="utf-8"))
    assert "synthetic" in fixture
    sources = json.loads((FIXTURES / "sources.json").read_text(encoding="utf-8"))
    assert sources["synthetic"] == ["bash_unresolvable.json"]
    row, recorded = _record_rows(tmp_path, "PreToolUse", "Bash")
    payload = _script(tmp_path, "payload.json", json.dumps({"cwd": str(tmp_path), **fixture}))
    proc = _bridge(tmp_path, ["replay", "--event", "tool.execute.before", "--payload", str(payload)],
                   AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])), RECORD_FILE=str(recorded))
    assert proc.returncode in (0, 1)
    assert _recorded(recorded)[0]["tool_input"] == {"command": fixture["input"]["command"]}


def test_fixtures_from_recorded_events(tmp_path):
    from opencode_probe import core, record

    sources = json.loads((FIXTURES / "sources.json").read_text(encoding="utf-8"))
    import hashlib

    for name, meta in sources["fixtures"].items():
        digest = hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()
        assert digest == meta["sha256"], f"{name} differs from its recorded sha256"
    state = core.state_dir()
    found = record.pinned_record(state, core.read_pin().get("last_pass", {}).get("mechanisms"))
    if found is None:
        pytest.skip("the machine-local probe state holds no pinned mechanisms record to compare the fixtures with")
    run_dir = found[0].parent
    compared = 0
    for name, meta in sources["fixtures"].items():
        log = run_dir / meta["source"]
        if not log.is_file():
            pytest.skip(f"the machine-local event log {log} is absent")
        line = log.read_text(encoding="utf-8").splitlines()[meta["line"] - 1]
        recorded = json.loads(line)["entry"]["input"]
        text = (FIXTURES / name).read_text(encoding="utf-8").replace(STATE_TOKEN, str(state))
        assert json.loads(text) == recorded, f"{name} differs from {meta['source']} line {meta['line']}"
        compared += 1
    assert compared == len(sources["fixtures"])


def test_extra_rows_channel_runs_per_session_rows(tmp_path):
    denier = _script(tmp_path, "deny_row.py", DENIER)
    record_row, recorded = _record_rows(tmp_path, "PreToolUse", "Bash")
    deny_row = {"event": "PreToolUse", "matcher": "Bash", "script": str(denier), "timeout_s": 20}
    data = _fixture(tmp_path, "shell_before.json")
    proc = _event(tmp_path, "tool.execute.before", data, [record_row, deny_row])
    assert proc.returncode == 0, proc.stderr
    verdict = json.loads(proc.stdout)
    assert verdict["decision"] == "deny" and "extra-deny" in verdict["reason"] and verdict["script"] == "deny_row.py"
    assert len(_recorded(recorded)) == 1
    other = _event(tmp_path, "tool.execute.before", {**data, "tool": "write", "input": {"path": str(tmp_path / "x"), "content": "y"}},
                   [deny_row])
    assert json.loads(other.stdout)["decision"] == "allow"


def test_worktree_and_session_move_tools_denied(tmp_path):
    for tool in sorted(oe.DENIED_BY_NAME):
        assert oe.denied_by_name(tool)
        proc = _bridge(tmp_path, ["event", "tool.execute.before"],
                       json.dumps({"tool": tool, "sessionID": "ses_d", "id": "call_d", "input": {}}))
        verdict = json.loads(proc.stdout)
        assert proc.returncode == 0 and verdict["decision"] == "deny" and tool in verdict["reason"]
    steps = [{"hook": "tool.execute.before", "input": {"tool": t, "sessionID": "ses_d", "id": "c", "input": {}}}
             for t in sorted(oe.DENIED_BY_NAME)]
    result = _shim(tmp_path, steps)
    assert all(r["threw"] and "denied" in r["threw"] for r in result["results"])
    assert not oe.denied_by_name("shell")


@pytest.mark.parametrize("tool", ["unmappedtool", "apply_patch", "todowrite", "task", "lsp", "mcp__x__y",
                                  "other_touch"])
def test_unknown_tool_refused_without_any_matcherless_row(tmp_path, tool):
    """The real parity table has no matcherless PreToolUse row, so a tool no row names would pass them
    all: a tool that is not a built-in, a plugin tool or a tool of a configured MCP server is refused."""
    row, recorded = _record_rows(tmp_path, "PreToolUse", "Bash")
    data = {"tool": tool, "sessionID": "ses_u", "id": "call_u", "input": {}}
    proc = _event(tmp_path, "tool.execute.before", data, [row], servers=["probesrv"])
    verdict = json.loads(proc.stdout)
    assert proc.returncode == 0 and verdict["decision"] == "deny", proc.stdout + proc.stderr
    assert verdict["reason"].startswith("refused: unclassified ") and verdict["script"] == "opencode-gate-bridge"
    assert not Path(recorded).exists()


def test_underscore_does_not_make_an_mcp_tool():
    assert oe.claude_tool("apply_patch") is None and oe.claude_tool("probesrv_touch") is None
    servers = frozenset({"probesrv", "probe", "probe_long"})
    assert oe.claude_tool("probesrv_touch", servers=servers) == "mcp__probesrv__touch"
    assert oe.claude_tool("probe_long_x", servers=servers) == "mcp__probe_long__x", "the longest server wins"
    assert oe.claude_tool("probesrv_", servers=servers) is None
    assert oe.claude_tool("probesrv", servers=servers) is None
    assert oe.claude_tool("probe_tool", frozenset({"probe_tool"}), servers) is None, "fits a server and a plugin id"
    assert oe.claude_tool("probe_tool", frozenset({"probe_tool"}), frozenset({"probesrv"})) == "plugin__probe_tool"


def test_star_matcher_matches_every_tool_like_claude(tmp_path):
    row = oe.Row("PreToolUse", "*", "s.py", "", 5, "layer")
    assert row.matches("Write") and row.matches("mcp__a__b") and row.matches(None)
    assert not oe.Row("PreToolUse", "Write", "s.py", "", 5, "layer").matches("Bash")
    recorder, recorded = _record_rows(tmp_path, "PreToolUse", "*")
    data = {"tool": "read", "sessionID": "ses_s", "id": "call_s", "input": {"path": str(tmp_path / "x")}}
    proc = _event(tmp_path, "tool.execute.before", data, [recorder])
    assert proc.returncode == 0 and json.loads(proc.stdout)["decision"] == "allow", proc.stderr
    assert _recorded(recorded)[0]["tool_name"] == "Read"


def _bridge_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("opencode_gate_bridge_under_test", BRIDGE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_empty_parity_table_is_an_error_not_allow_all(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setattr(oe, "_core_rows", lambda: [])
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "oc"))
    monkeypatch.delenv(oe.EXTRA_ROWS_ENV, raising=False)
    for name, value in oe.PROJECT_CONFIG_OFF.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("OPENCODE_CONFIG_PROJECT_DISABLE", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool": "read", "id": "c", "sessionID": "ses_e", "input": {}})))
    assert _bridge_module().main(["event", "tool.execute.before", "--layer-root", str(tmp_path)]) == 2
    assert "EmptyParityTable" in capsys.readouterr().err
    with pytest.raises(oe.EmptyParityTable):
        oe.require_pretool_rows([oe.Row("PreToolUse", None, "s.py", "", 5, "extra")])
    oe.require_pretool_rows([oe.Row("PreToolUse", None, "s.py", "", 5, "core")])


def test_core_hook_row_wired_needs_the_bridge_and_a_parity_row():
    bridged = {oe.GATE_BRIDGE_ENV: "/opt/opencode-gate-bridge.py"}
    answer = ("hook-ask-answer-record.py", "PostToolUse", "AskUserQuestion")

    assert oe.core_hook_row_wired(*answer, environ=bridged) is True
    assert oe.core_hook_row_wired(*answer, environ={}) is False
    assert oe.core_hook_row_wired("hook-no-such-gate.py", "PostToolUse", "AskUserQuestion", environ=bridged) is False


def test_hook_timeout_or_foreign_exit_code_allows_the_call(tmp_path):
    """Deliberate parity with Claude Code's hook protocol: only exit 2 (or a JSON deny) blocks a tool call;
    a hook that times out, or exits with any other non-zero code, is a non-blocking error and the call runs."""
    exit_one = _script(tmp_path, "exit1.py", "import sys\nsys.exit(1)\n")
    sleeper = _script(tmp_path, "sleeper.py", "import time\ntime.sleep(60)\n")
    rows = [{"event": "PreToolUse", "matcher": "Write", "script": str(exit_one), "timeout_s": 20},
            {"event": "PreToolUse", "matcher": "Write", "script": str(sleeper), "timeout_s": 1}]
    data = {"tool": "write", "sessionID": "ses_p", "id": "call_p", "input": {"path": str(tmp_path / "x"), "content": "c"}}
    proc = _event(tmp_path, "tool.execute.before", data, rows)
    assert proc.returncode == 0 and json.loads(proc.stdout)["decision"] == "allow", proc.stdout + proc.stderr
    denier = _script(tmp_path, "denier.py", DENIER)
    proc = _event(tmp_path, "tool.execute.before", data, [{**rows[0], "script": str(denier)}])
    assert json.loads(proc.stdout)["decision"] == "deny"


def _call(tmp_path, tool, args, call="call_x", **more):
    return {"tool": tool, "sessionID": "ses_t", "id": call, "cwd": str(tmp_path), "input": args, **more}


def test_patch_calls_are_refused_by_the_bridge_whatever_the_rows_say(tmp_path):
    """``patch`` is the gpt family's file editor and cannot be switched off alone (probe A5): the bridge does not
    imitate how OpenCode applies it, it refuses every call, and no row is even run."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    data = _call(tmp_path, "patch", {"patchText": "*** Begin Patch\n*** Add File: x\n+x\n*** End Patch"})
    verdict = json.loads(_event(tmp_path, "tool.execute.before", data, [row]).stdout)
    assert verdict["decision"] == "deny" and verdict["script"] == "opencode-gate-bridge"
    assert verdict["reason"].startswith("refused: refused-tool ") and oe.REFUSED_TOOLS["patch"] in verdict["reason"]
    assert not Path(recorded).exists()
    assert oe.claude_tool("patch") is None and "patch" not in oe.ARGUMENT_CLASSES


def test_patch_refusal_reason_names_the_editor(tmp_path):
    """The patch refusal names the gated editor by its own ids, not just "an editor" — a family reading the
    refusal is told what to call instead of ``patch`` (E1)."""
    data = _call(tmp_path, "patch", {"patchText": "*** Begin Patch\n*** Add File: x\n+x\n*** End Patch"})
    verdict = json.loads(_event(tmp_path, "tool.execute.before", data, []).stdout)
    assert verdict["decision"] == "deny"
    for editor_id in oe.EDITOR_TOOLS:
        assert editor_id in verdict["reason"], verdict["reason"]


# What OpenCode 2.3.2 did with each written form of a path argument, as adapter probe A6 recorded it
# (record ``path_forms``): ``(written form, session directory, home, what resolve_path must give)``.
D, H = "/work/sub", "/home/u"
RESOLVER_FORMS = [
    ("pf-seed", D, H, "/work/sub/pf-seed"), ("./pf-seed", D, H, "/work/sub/pf-seed"),
    ("sub2/./x", D, H, "/work/sub/sub2/x"), ("sub2/../x", D, H, "/work/sub/x"), ("..", D, H, "/work"),
    ("../pf-seed", D, H, "/work/pf-seed"), ("", D, H, "/work/sub"),
    ("~", D, H, "/home/u"), ("~/", D, H, "/home/u"), ("~/pf-seed", D, H, "/home/u/pf-seed"),
    ("~/../x", D, H, "/home/x"),
    ("~nobody", D, H, "/work/sub/~nobody"), ("~nobody/x", D, H, "/work/sub/~nobody/x"),
    ("$HOME/x", D, H, "/work/sub/$HOME/x"), ("${HOME}/x", D, H, "/work/sub/${HOME}/x"),
    ("file:///a/b", D, H, "/work/sub/file:/a/b"), ("sub2\\x", D, H, "/work/sub/sub2\\x"),
    ("/etc/hostname", D, H, "/etc/hostname"), ("//etc/hostname", D, H, "/etc/hostname"), ("//tmp", D, H, "/tmp"),
    ("/a//b", D, H, "/a/b"),
]


@pytest.mark.parametrize("given, directory, home, expected", RESOLVER_FORMS)
def test_resolve_path_gives_what_opencode_did_with_each_recorded_form(monkeypatch, given, directory, home, expected):
    monkeypatch.setenv("HOME", home)
    assert oe.resolve_path(given, directory) == expected


@pytest.mark.parametrize("given, directory, home", [
    ("~//x", D, H), ("~", D, ""), ("~/x", D, "relative"), ("x", "", H), ("", "", H), ("x", "rel/dir", H),
    ("a\0b", D, H), (7, D, H), (["a"], D, H)])
def test_resolve_path_refuses_a_form_it_was_not_recorded_to_handle(monkeypatch, given, directory, home):
    monkeypatch.setenv("HOME", home)
    with pytest.raises(oe.UnresolvablePath):
        oe.resolve_path(given, directory)


def test_resolve_path_leaves_a_missing_argument_missing_and_reads_home_from_the_environment(monkeypatch):
    assert oe.resolve_path(None, D) is None
    monkeypatch.setenv("HOME", "/home/env")
    assert oe.resolve_path("~/x", D) == "/home/env/x"


def _canon_home(tmp_path):
    home = tmp_path / "home"
    canon = home / "claude-agent-instructions"
    canon.mkdir(parents=True)
    (canon / "tracked.txt").write_text("x\n", encoding="utf-8")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "tracked.txt"], [*identity, "commit", "-q", "-m", "seed"]):
        subprocess.run(["git", "-C", str(canon), *args], check=True, timeout=60, capture_output=True)
    return home, canon


def test_a_tilde_write_into_a_canon_checkout_is_refused_by_the_real_row(tmp_path):
    """``~/`` is the home directory for OpenCode, so the rows must see the absolute path they would see
    from Claude: the real canon read-only row then refuses it, from any session directory."""
    home, canon = _canon_home(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = {"HOME": str(home), "CLAUDE_INSTRUCTIONS_REPO": str(canon)}
    for tool, args in [("write", {"path": "~/claude-agent-instructions/new.txt", "content": "c"}),
                       ("edit", {"path": "~/claude-agent-instructions/tracked.txt", "oldString": "x", "newString": "y"})]:
        data = _call(elsewhere, tool, args)
        verdict = json.loads(_event(tmp_path, "tool.execute.before", data, [], **env).stdout)
        assert verdict["decision"] == "deny" and verdict["script"] == "hook-guard-canon-readonly.py", (tool, verdict)
    assert not (canon / "new.txt").exists()
    plain = _call(elsewhere, "write", {"path": "~/free.txt", "content": "c"})
    assert json.loads(_event(tmp_path, "tool.execute.before", plain, [], **env).stdout)["decision"] == "allow"


NARROW = '{\n  "permissions": {\n    "allow": []\n  }\n}\n'
WIDEN = {"oldString": '"allow": []', "newString": '"allow": ["Bash(*)"]'}


def test_a_tilde_edit_of_the_live_settings_file_is_refused_by_the_real_row(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    settings = home / ".claude" / "settings.json"
    settings.write_text(NARROW, encoding="utf-8")
    data = _call(tmp_path, "edit", {"path": "~/.claude/settings.json", **WIDEN})
    proc = _event(tmp_path, "tool.execute.before", data, [], HOME=str(home),
                  CLAUDE_PERMISSION_GUARD_LOG=str(tmp_path / "guard.jsonl"))
    verdict = json.loads(proc.stdout)
    assert verdict["decision"] == "deny" and verdict["script"] == "hook-guard-permission-surface.py", proc.stdout
    assert settings.read_text(encoding="utf-8") == NARROW
    (home / "notes.txt").write_text("a", encoding="utf-8")
    harmless = _call(tmp_path, "edit", {"path": "~/notes.txt", "oldString": "a", "newString": "b"})
    assert json.loads(_event(tmp_path, "tool.execute.before", harmless, [], HOME=str(home)).stdout)["decision"] == "allow"


def _edit_verdict(tmp_path, target, old, rows=()):
    data = _call(tmp_path, "edit", {"path": str(target), "oldString": old, "newString": "n"})
    return json.loads(_event(tmp_path, "tool.execute.before", data, list(rows)).stdout)


def test_an_edit_whose_old_string_is_not_in_the_file_exactly_is_refused_before_any_row_runs(tmp_path):
    """OpenCode matches oldString fuzzily (curly quotes, indentation); the rows would see another edit than the
    one made. Reverting the ``require_exact_edit`` call in ``build_payload`` turns the first verdict to allow."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    target = tmp_path / "f.txt"
    target.write_text("say 'hi'\n    indented\n", encoding="utf-8")
    for fuzzy in ("say ‘hi’", "\tindented", "say  'hi'"):
        verdict = _edit_verdict(tmp_path, target, fuzzy, [row])
        assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: argument "), (fuzzy, verdict)
    assert not Path(recorded).exists()
    assert target.read_text(encoding="utf-8") == "say 'hi'\n    indented\n"
    assert _edit_verdict(tmp_path, target, "say 'hi'", [row])["decision"] == "allow"
    assert _edit_verdict(tmp_path, target, "", [row])["decision"] == "allow"


def test_an_edit_whose_old_string_occurs_more_than_once_needs_replace_all(tmp_path):
    """OpenCode tries a looser replacer when oldString is not unique. Pinned by changing the uniqueness test of
    ``require_exact_edit`` (``first != data.rfind(needle)``) to ``False``: the first two verdicts turn to allow."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    target = tmp_path / "f.txt"
    target.write_text("foo\nfoo\n  foo\n", encoding="utf-8")
    overlap = tmp_path / "o.txt"
    overlap.write_text("aaa", encoding="utf-8")
    for path, old in ((target, "foo"), (overlap, "aa")):
        verdict = _edit_verdict(tmp_path, path, old, [row])
        assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: argument "), (path, verdict)
    assert not Path(recorded).exists()
    data = _call(tmp_path, "edit", {"path": str(target), "oldString": "foo", "newString": "n", "replaceAll": True})
    assert json.loads(_event(tmp_path, "tool.execute.before", data, [row]).stdout)["decision"] == "allow"
    assert _edit_verdict(tmp_path, target, "  foo", [row])["decision"] == "allow", "a text that occurs once passes"


# --- gated editor tools (stage 17): agent_edit / agent_write lift the "Patch." limit for the host's other
# model families, judged and re-checked exactly as the built-in ``Edit``/``Write`` they are judged as (E1-E9).

def _editor_write(tmp_path, tool, args, cwd=None, **more):
    payload = {"tool": tool, "input": args, "cwd": str(cwd if cwd is not None else tmp_path)}
    return _bridge(tmp_path, ["editor-write"], json.dumps(payload), **more)


def test_editor_tools_map_to_edit_and_write():
    """E1: the gated editor ids are exactly the two built-ins the ``patch``-only families lack, reusing the
    built-in's own ``ARGUMENT_CLASSES`` entry (``_argument_class_key``) rather than carrying one of their own."""
    assert oe.EDITOR_TOOLS == {"agent_edit": "Edit", "agent_write": "Write"}
    for editor_id, claude_name in oe.EDITOR_TOOLS.items():
        assert editor_id not in oe.ARGUMENT_CLASSES
        assert oe._argument_class_key(editor_id) == claude_name.lower()
        assert oe.classify_tool(editor_id) == claude_name
        assert oe.claude_tool(editor_id) == claude_name


def test_editor_ids_collide_with_nothing():
    """E1/R12: the gated editor ids are declared in exactly one place and collide with no other reserved
    name — the Negative control's own mutation target (``'EDITOR_TOOLS: dict[str, str] = {'``) occurs on
    exactly one line."""
    source = Path(oe.__file__).read_text(encoding="utf-8")
    assert sum(1 for line in source.splitlines() if "EDITOR_TOOLS: dict[str, str] = {" in line) == 1
    assert set(oe.EDITOR_TOOLS) & set(oe.BUILTIN_TOOLS) == set()
    assert set(oe.EDITOR_TOOLS) & set(oe.REFUSED_TOOLS) == set()
    assert set(oe.EDITOR_TOOLS) <= oe.RESERVED_SERVER_NAMES
    assert len(set(oe.EDITOR_TOOLS)) == len(oe.EDITOR_TOOLS)


def test_editor_call_runs_edit_rows_and_writes_only_judged_content(tmp_path):
    """E1: an ``agent_edit``/``agent_write`` call is judged by the same ``Edit``/``Write`` rows as the built-in,
    and the bytes ``editor-write`` later writes are exactly what the before-hook's row saw judged."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    target = tmp_path / "f.txt"
    target.write_text("old\n", encoding="utf-8")
    edit_args = {"path": str(target), "oldString": "old", "newString": "new"}
    verdict = json.loads(_event(tmp_path, "tool.execute.before", _call(tmp_path, "agent_edit", edit_args),
                                [row]).stdout)
    assert verdict["decision"] == "allow", verdict
    row_payload = _recorded(recorded)[-1]
    assert row_payload["tool_name"] == "Edit"
    assert row_payload["tool_input"]["old_string"] == "old" and row_payload["tool_input"]["new_string"] == "new"
    write = _editor_write(tmp_path, "agent_edit", edit_args)
    assert write.returncode == 0, write.stderr
    assert target.read_text(encoding="utf-8") == "new\n"

    write_args = {"path": str(target), "content": "overwritten"}
    verdict = json.loads(_event(tmp_path, "tool.execute.before",
                                _call(tmp_path, "agent_write", write_args, call="c2"), [row]).stdout)
    assert verdict["decision"] == "allow", verdict
    assert _recorded(recorded)[-1]["tool_name"] == "Write"
    write = _editor_write(tmp_path, "agent_write", write_args)
    assert write.returncode == 0, write.stderr
    assert target.read_text(encoding="utf-8") == "overwritten"


def test_editor_call_runs_post_tool_use_rows_and_records_edit_or_write_in_shadow_transcript(tmp_path):
    """E1: an ``agent_write`` call's after-hook row, and its shadow-transcript record, both see it as a plain
    ``Write`` call — never the raw OpenCode id — so a row or transcript reader keyed on the built-in matches it."""
    row, recorded = _record_rows(tmp_path, "PostToolUse")
    target = tmp_path / "f.txt"
    args = {"path": str(target), "content": "hi"}
    data = _call(tmp_path, "agent_write", args, result={"content": [{"type": "text", "text": "hi"}]})
    before = _event(tmp_path, "tool.execute.before", data, [])
    assert json.loads(before.stdout)["decision"] == "allow", before.stdout
    after = _event(tmp_path, "tool.execute.after", data, [row])
    assert json.loads(after.stdout)["decision"] == "allow", after.stdout
    assert _recorded(recorded)[-1]["tool_name"] == "Write"
    transcript = oe.shadow_transcript_path(tmp_path / "oc", "ses_t")
    records = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines() if line.strip()]
    tool_use = next(r for r in records if r["message"]["content"][0].get("type") == "tool_use")
    assert tool_use["message"]["content"][0]["name"] == "Write"


def test_editor_bridge_error_writes_nothing(tmp_path):
    """E2: any refusal ``editor-write`` meets on its own re-check (here E6's child write-scope check, denying a
    child whose config carries no entries) leaves the target's bytes exactly as they were — the write is the
    call's very last statement, past every check (``cmd_editor_write``, ``main``'s catch-all)."""
    target = tmp_path / "f.txt"
    target.write_text("before\n", encoding="utf-8")
    config_path = tmp_path / "child.json"
    config_path.write_text(json.dumps({"agents": {"a": {"permissions": []}}}), encoding="utf-8")
    result = _editor_write(tmp_path, "agent_edit",
                           {"path": str(target), "oldString": "before", "newString": "after"},
                           OPENCODE_CONFIG=str(config_path))
    assert result.returncode != 0 and "ChildWriteRefused" in result.stderr, result.stderr
    assert target.read_text(encoding="utf-8") == "before\n"


def test_editor_config_dir_and_credential_paths_refused(tmp_path):
    """E5: a gated editor call at a protected path (``oe.protected_paths``: here the integration directory) or
    a credential path (``oe.credential_paths``: here the configured credential file) is refused before any
    write, for both ``agent_edit`` and ``agent_write`` — the same two checks ``prepare_editor_write`` runs
    (``require_no_config_dir_write``, ``require_no_credential_write``), re-exercised through a real
    ``editor-write`` bridge call."""
    secrets = _credentials(tmp_path)
    secret_target = secrets / "f.txt"
    secret_target.write_text("old\n", encoding="utf-8")
    result = _editor_write(tmp_path, "agent_write", {"path": str(secret_target), "content": "new"})
    assert result.returncode != 0 and "CredentialWrite" in result.stderr, result.stderr
    assert secret_target.read_text(encoding="utf-8") == "old\n"

    protected_target = tmp_path / "oc" / "f.txt"
    result = _editor_write(tmp_path, "agent_write", {"path": str(protected_target), "content": "new"})
    assert result.returncode != 0 and "ConfigDirWrite" in result.stderr, result.stderr
    assert not protected_target.exists()

    edit_target = secrets / "g.txt"
    edit_target.write_text("old\n", encoding="utf-8")
    result = _editor_write(tmp_path, "agent_edit",
                           {"path": str(edit_target), "oldString": "old", "newString": "new"})
    assert result.returncode != 0 and "CredentialWrite" in result.stderr, result.stderr
    assert edit_target.read_text(encoding="utf-8") == "old\n"


def test_editor_refuses_when_file_changed_after_judgment(tmp_path, monkeypatch, capsys):
    """E3: a target that changed since ``prepare_editor_write`` judged it is not written — pinned by forcing the
    bare ``editor_file_unchanged`` reference ``cmd_editor_write`` calls (E8 iii: its only call site in the
    bridge) to say "changed", and confirming the call stops there rather than reach ``apply_editor_write``. The
    real race this guards — the target changing for real between that judgment and the check — is confirmed
    against the pure primitives, since a single ``editor-write`` call leaves no real window to race against."""
    import io

    target = tmp_path / "f.txt"
    target.write_text("old\n", encoding="utf-8")
    module = _bridge_module()
    monkeypatch.setattr(module, "editor_file_unchanged", lambda *a, **k: False)
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "oc"))
    monkeypatch.setenv("OPENCODE_CONFIG", str(opencode_launch.launch_config_file(tmp_path / "oc")))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"tool": "agent_edit", "cwd": str(tmp_path),
         "input": {"path": str(target), "oldString": "old", "newString": "new"}})))
    assert module.main(["editor-write"]) == 2
    assert "EditorFileChanged" in capsys.readouterr().err
    assert target.read_text(encoding="utf-8") == "old\n"

    prepared = oe.prepare_editor_write("agent_edit", {"path": str(target), "oldString": "old", "newString": "n2"},
                                       str(tmp_path))
    target.write_text("changed-for-real\n", encoding="utf-8")
    assert oe.editor_file_unchanged(str(target), prepared["snapshot"]) is False


def test_editor_shared_call_id_writes_only_own_judged_content(tmp_path):
    """E4: ``editor-write``'s own payload carries no call id at all (``{tool, input, cwd}``) — two calls that
    happen to share a before-hook call id still each write exactly their own judged content, independently."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("one\n", encoding="utf-8")
    b.write_text("two\n", encoding="utf-8")
    for target, old, new in ((a, "one", "ONE"), (b, "two", "TWO")):
        args = {"path": str(target), "oldString": old, "newString": new}
        verdict = json.loads(_event(tmp_path, "tool.execute.before",
                                    _call(tmp_path, "agent_edit", args, call="call_shared"), [row]).stdout)
        assert verdict["decision"] == "allow", verdict
        write = _editor_write(tmp_path, "agent_edit", args)
        assert write.returncode == 0, write.stderr
    assert a.read_text(encoding="utf-8") == "ONE\n"
    assert b.read_text(encoding="utf-8") == "TWO\n"


def test_editor_identical_arguments_later_denial_not_written_by_earlier_call(tmp_path):
    """E4/E6: an ``editor-write`` call re-checks the child's current write grant from the config file itself,
    every time — nothing an earlier call's own success could leave cached — so a later call with the same
    arguments, once the grant has narrowed, is refused rather than reuse the earlier allow."""
    target = tmp_path / "f.txt"
    target.write_text("old\n", encoding="utf-8")
    config_path = tmp_path / "child.json"
    config_path.write_text(json.dumps({"agents": {"a": {"permissions": [
        {"action": "edit", "resource": "*", "effect": "allow"}]}}}), encoding="utf-8")
    args = {"path": str(target), "oldString": "old", "newString": "new"}
    first = _editor_write(tmp_path, "agent_edit", args, OPENCODE_CONFIG=str(config_path))
    assert first.returncode == 0, first.stderr
    assert target.read_text(encoding="utf-8") == "new\n"

    config_path.write_text(json.dumps({"agents": {"a": {"permissions": []}}}), encoding="utf-8")
    again = _editor_write(tmp_path, "agent_edit", {"path": str(target), "oldString": "new", "newString": "again"},
                         OPENCODE_CONFIG=str(config_path))
    assert again.returncode != 0, again.stderr
    assert target.read_text(encoding="utf-8") == "new\n"


def test_editor_keeps_no_state_outside_protected_paths(tmp_path):
    """E7: an ``editor-write`` call creates no file besides the target itself — the atomic write's own temp
    sibling is renamed into it, never left behind — no new, forgeable state anywhere else (K8)."""
    target = tmp_path / "work" / "f.txt"
    target.parent.mkdir()
    target.write_text("old\n", encoding="utf-8")
    before = {p for p in tmp_path.rglob("*") if p.is_file()}
    result = _editor_write(tmp_path, "agent_edit", {"path": str(target), "oldString": "old", "newString": "new"})
    assert result.returncode == 0, result.stderr
    after = {p for p in tmp_path.rglob("*") if p.is_file()}
    assert after - before == set(), f"unexpected new files: {after - before}"


def test_root_launch_record_distinguishes_root_from_child(tmp_path):
    """D9/E6: the root-vs-child discriminator (``opencode_spawn.is_root_launch``, read through
    ``require_child_write_scope``) is positive evidence — the fixed path a real root launch writes its
    config to (``opencode_launch.launch_config_file``) — never an absence. A real root environment
    (``opencode_launch.env_delta``, the same function a launch uses) is bounded only by the rows; a spawned
    child built FROM that same root environment as its base (``opencode_spawn.child_env``, proving a child
    cannot inherit root status by starting from one) is refused; and an environment carrying no
    ``OPENCODE_CONFIG`` record at all is refused too, never read as unconfined."""
    integration = tmp_path / "integration"
    root_env = opencode_launch.env_delta(integration, "999.0.0", environ={})
    target = tmp_path / "f.txt"
    target.write_text("old\n", encoding="utf-8")

    oe.require_child_write_scope(str(target), str(tmp_path), root_env)
    assert target.read_text(encoding="utf-8") == "old\n"

    layout = opencode_spawn.spawn_layout("spawn-1", integration=integration)
    child_env = opencode_spawn.child_env(root_env, layout, bridge=root_env[oe.GATE_BRIDGE_ENV])
    with pytest.raises(oe.ChildWriteRefused):
        oe.require_child_write_scope(str(target), str(tmp_path), child_env)

    no_record_env = {k: v for k, v in root_env.items() if k != oe.OPENCODE_CONFIG_ENV}
    with pytest.raises(oe.ChildWriteRefused):
        oe.require_child_write_scope(str(target), str(tmp_path), no_record_env)


def test_is_root_launch_is_positive_evidence_not_merely_absence(tmp_path):
    """D9/rule 8's own clause (``clause_set.toml``'s ``d9.positive_evidence_not_absence``): plain
    assertions directly on ``is_root_launch``, so a reversion to the pre-fix absence check (root
    whenever ``OPENCODE_CONFIG`` is merely unset, E6) reddens by assertion -- unlike
    ``test_root_launch_record_distinguishes_root_from_child`` above, whose own two refusal checks ride
    ``pytest.raises`` and so would redden by ``Failed: DID NOT RAISE`` instead, which the clause walker's
    assertion-only grading does not accept as a good failure."""
    integration = tmp_path / "integration"
    root_env = opencode_launch.env_delta(integration, "999.0.0", environ={})
    assert opencode_spawn.is_root_launch(root_env) is True

    layout = opencode_spawn.spawn_layout("spawn-1", integration=integration)
    child_env = opencode_spawn.child_env(root_env, layout, bridge=root_env[oe.GATE_BRIDGE_ENV])
    assert opencode_spawn.is_root_launch(child_env) is False

    no_record_env = {k: v for k, v in root_env.items() if k != oe.OPENCODE_CONFIG_ENV}
    assert opencode_spawn.is_root_launch(no_record_env) is False


def test_an_edit_of_a_file_the_bridge_cannot_read_exactly_is_refused(tmp_path):
    (tmp_path / "real.txt").write_text("a", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(tmp_path / "real.txt")
    (tmp_path / "dir").mkdir()
    big = tmp_path / "big.txt"
    big.write_bytes(b"a" * (oe.EDIT_FILE_MAX_BYTES + 1))
    for target in (tmp_path / "missing.txt", tmp_path / "link.txt", tmp_path / "dir", big):
        verdict = _edit_verdict(tmp_path, target, "a")
        assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: argument "), (target, verdict)


@pytest.mark.parametrize("tool, args", [
    ("write", {"path": "~//x", "content": "c"}), ("read", {"path": "a\0b"}), ("edit", {"path": 7, "oldString": "o", "newString": "n"}),
    ("grep", {"pattern": "p", "path": "~//x"}), ("glob", {"pattern": "*", "path": "~//x"})])
def test_an_unrecorded_path_form_is_refused_before_any_row_runs(tmp_path, tool, args):
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    verdict = json.loads(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row]).stdout)
    assert verdict["decision"] == "deny", verdict
    assert verdict["reason"].startswith(("refused: path-form ", "refused: argument ")), verdict
    assert not Path(recorded).exists()


def test_relative_paths_reach_the_rows_absolute(tmp_path):
    row, recorded = _record_rows(tmp_path, "PreToolUse", "Read|Write|Edit|Glob|Grep")
    directory = str(tmp_path)
    (tmp_path / "e.txt").write_text("o", encoding="utf-8")
    steps = [("read", {"path": "a/../r.txt"}), ("write", {"path": "w.txt", "content": "c"}),
             ("edit", {"path": "e.txt", "oldString": "o", "newString": "n"}), ("grep", {"pattern": "p", "path": "g"}),
             ("glob", {"pattern": "*.py"}), ("read", {"path": "/abs/x"})]
    for index, (tool, args) in enumerate(steps):
        proc = _event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args, f"c{index}"), [row])
        assert proc.stdout, (tool, proc.returncode, proc.stderr[-400:])
        assert json.loads(proc.stdout)["decision"] == "allow", (tool, proc.stdout)
    inputs = [p["tool_input"] for p in _recorded(recorded)]
    assert [i.get("file_path") or i.get("path") for i in inputs] == [
        f"{directory}/r.txt", f"{directory}/w.txt", f"{directory}/e.txt", f"{directory}/g", None, "/abs/x"]


@pytest.mark.parametrize("tool, args", [
    ("read", {"path": "r.txt"}), ("write", {"path": "w", "content": "c"}), ("glob", {"pattern": "*"}),
    ("grep", {"pattern": "p"}), ("shell", {"command": "true"}), ("execute", {"code": "x"}),
    ("webfetch", {"url": "http://example.invalid"}), ("probesrv_touch", {"a": 1}), ("patch", {"patchText": "x"})])
def test_a_tool_call_whose_session_directory_is_unknown_is_refused_for_every_tool(tmp_path, tool, args):
    """Nothing of this process's own directory stands in for the one the session runs in: a path- or
    cwd-dependent call without it is refused, a shell call included, and no row runs."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    for directory in ({"cwd": ""}, {"cwd": None}):
        data = {**_call(tmp_path, tool, args), **directory}
        verdict = json.loads(_event(tmp_path, "tool.execute.before", data, [row], servers=["probesrv"]).stdout)
        assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: "), (tool, verdict)
        assert verdict["reason"].split()[1] in ("directory", "refused-tool"), (tool, verdict)
    missing = {k: v for k, v in _call(tmp_path, tool, args).items() if k != "cwd"}
    proc = _bridge(tmp_path, ["event", "tool.execute.before"], json.dumps(missing))
    assert json.loads(proc.stdout)["decision"] == "deny"
    assert not Path(recorded).exists()


def test_no_working_directory_fallback_is_left_in_the_decision_path():
    text = BRIDGE.read_text(encoding="utf-8")
    decide = text[text.index("def _decide_call"):text.index("def _decide(")]
    assert "getcwd" not in decide


def test_shell_workdir_is_the_directory_the_hooks_see_the_command_run_in(tmp_path):
    """OpenCode runs a shell call in its ``workdir`` (probe A6), resolved like any path: a hook sees it as the
    payload ``cwd``, as it would see the directory of a Claude Bash call."""
    row, recorded = _record_rows(tmp_path, "PreToolUse", "Bash")
    home = tmp_path / "home"
    for name in ("home", "sub", "$HOME"):
        (tmp_path / name).mkdir()
    expected = [str(tmp_path), f"{tmp_path}/sub", f"{tmp_path}", str(home), str(home), "/tmp", f"{tmp_path}/$HOME"]
    forms = [None, "sub", "", "~", "~/", "//tmp", "$HOME"]
    for index, form in enumerate(forms):
        args = {"command": "true"} if form is None else {"command": "true", "workdir": form}
        proc = _event(tmp_path, "tool.execute.before", _call(tmp_path, "shell", args, f"s{index}"), [row], HOME=str(home))
        assert proc.returncode == 0 and json.loads(proc.stdout)["decision"] == "allow", (form, proc.stderr[-300:])
    got = [p["cwd"] for p in _recorded(recorded)]
    assert got == expected[:2] + [str(tmp_path)] + expected[3:]
    assert all("workdir" not in p["tool_input"] for p in _recorded(recorded))
    bad = _call(tmp_path, "shell", {"command": "true", "workdir": "~//x"})
    assert json.loads(_event(tmp_path, "tool.execute.before", bad, [row], HOME=str(home)).stdout)["decision"] == "deny"


def test_no_bridge_path_opens_the_file_a_tool_names(tmp_path, monkeypatch):
    """With ``patch`` refused, no gate path reads a file's content: the bridge shows the rows what the call
    says and never what its target holds. A refused write's content is the model's own, never the file's."""
    import builtins

    secret = tmp_path / "target.txt"
    secret.write_text("FILE-CONTENT-SENTINEL", encoding="utf-8")
    opened = []
    real_open = builtins.open
    real_os_open = os.open

    def watching_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    def watching_os_open(path, *args, **kwargs):
        opened.append(str(path))
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", watching_open)
    monkeypatch.setattr(os, "open", watching_os_open)
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "oc"))
    bridge = _bridge_module()
    rows = oe.load_rows([tmp_path / "layer"], None)
    transcript = oe.shadow_transcript_path(tmp_path / "oc", "ses_t")
    calls = [("read", {"path": str(secret)}), ("write", {"path": str(secret), "content": "c"}),
             ("patch", {"patchText": f"*** Update File: {secret}\n@@\n-x\n+y"}),
             ("grep", {"pattern": "p", "path": str(secret)}), ("glob", {"pattern": "*", "path": str(tmp_path)})]
    for index, (tool, args) in enumerate(calls):
        for event in ("tool.execute.before", "tool.execute.after"):
            try:
                bridge._decide_call(event, _call(tmp_path, tool, args, f"c{index}",
                                                 result={"content": [{"type": "text", "text": "out"}]}), rows,
                                    frozenset(), transcript)
            except oe.UnshowableCall:
                assert tool == "patch" and event == "tool.execute.before"
    assert str(secret) not in opened and str(secret.resolve()) not in opened
    edit = {"path": str(secret), "oldString": "FILE-CONTENT", "newString": "n"}
    bridge._decide_call("tool.execute.before", _call(tmp_path, "edit", edit, "c-edit"), rows, frozenset(), transcript)
    assert str(secret) in opened, "an edit is the one call whose file the bridge opens, to see oldString occurs in it"
    text = transcript.read_text(encoding="utf-8")
    assert "FILE-CONTENT-SENTINEL" not in text and "tool_use" in text


def _said_then_turn_end(tmp_path, rows):
    from lib import transcript_turns

    transcript = oe.shadow_transcript_path(tmp_path / "oc", "ses_t")
    said = {"sessionID": "ses_t", "text": "the understanding", "assistantMessageID": "m1", "ordinal": 0}
    for name, data in (("session.prompt", {"sessionID": "ses_t", "prompt": {"text": "go"}}),
                       (oe.TEXT_EVENT, said)):
        assert _event(tmp_path, name, data, rows).returncode == 0
    assert transcript_turns.delivered_final_texts(transcript) == [], "the turn is still open"
    verdict = json.loads(_event(tmp_path, "experimental.idle", {"sessionID": "ses_t", "background": []}, rows).stdout)
    return verdict, [text for text, _ in transcript_turns.delivered_final_texts(transcript)]


def test_a_turn_that_ended_makes_its_last_text_a_delivered_one(tmp_path):
    """OpenCode continues a session after a background shell without a prompt: the turn end itself is the
    boundary that lets the plan-delivery gate read the text before it as delivered."""
    verdict, delivered = _said_then_turn_end(tmp_path, [])
    assert verdict["decision"] == "allow" and delivered == ["the understanding"]


def test_a_turn_a_stop_row_holds_stays_open(tmp_path):
    denier = _script(tmp_path, "deny_row.py", DENIER)
    verdict, delivered = _said_then_turn_end(tmp_path, [{"event": "Stop", "script": str(denier), "timeout_s": 20}])
    assert verdict["decision"] == "deny" and delivered == []


def test_a_call_the_rows_were_not_shown_leaves_nothing_in_the_transcript(tmp_path):
    transcript = oe.shadow_transcript_path(tmp_path / "oc", "ses_t")
    data = _call(tmp_path, "patch", {"patchText": "*** Update File: f\n@@\n-x\n+y"})
    proc = _event(tmp_path, "tool.execute.before", data, [])
    assert json.loads(proc.stdout)["decision"] == "deny"
    assert not transcript.exists() or "patchText" not in transcript.read_text(encoding="utf-8")


def test_a_call_a_row_denied_keeps_no_input_in_the_transcript(tmp_path):
    transcript = oe.shadow_transcript_path(tmp_path / "oc", "ses_t")
    denier = _script(tmp_path, "deny_row.py", DENIER)
    row = {"event": "PreToolUse", "matcher": "Write", "script": str(denier), "timeout_s": 20}
    data = _call(tmp_path, "write", {"path": str(tmp_path / "x"), "content": "SECRET-BODY"})
    assert json.loads(_event(tmp_path, "tool.execute.before", data, [row]).stdout)["decision"] == "deny"
    text = transcript.read_text(encoding="utf-8")
    assert "SECRET-BODY" not in text
    (record,) = [json.loads(line) for line in text.splitlines()]
    assert record["message"]["content"][0]["refused"] is True


def test_the_shadow_transcripts_directory_is_a_credential_path(tmp_path):
    paths = oe.credential_paths(tmp_path / "oc", tmp_path / "agent", None)
    assert oe.transcripts_dir(tmp_path / "oc").resolve() in paths
    listed = json.loads(_bridge(tmp_path, ["credential-paths"]).stdout)
    assert str(oe.transcripts_dir(tmp_path / "oc").resolve()) in listed


# The inventory of every argument of every built-in the adapter maps, against the schemas probe A5 recorded.
RECORDED_ARGUMENTS = {
    "read": ["limit", "offset", "path"], "write": ["content", "path"],
    "edit": ["newString", "oldString", "path", "replaceAll"],
    "glob": ["hidden", "limit", "path", "pattern"],
    "grep": ["caseSensitive", "include", "limit", "literal", "path", "pattern"],
    "shell": ["background", "command", "timeout", "workdir"], "webfetch": ["format", "timeout", "url"],
    "websearch": ["query"], "question": ["questions"], "skill": ["id"],
    "subagent": ["agent", "description", "model", "prompt", "sessionID"], "execute": ["code"],
}


def _schemas(arguments=RECORDED_ARGUMENTS):
    """The shape of record A5's ``tool_schemas``: ``{tool: {"properties": {name: {"type": ...}}, "required": [...]}}``."""
    return {tool: {"properties": {n: {"type": oe._expected_type(n) or "string"} for n in names},
                   "required": sorted(oe.REQUIRED_ARGUMENTS.get(tool, ()))}
            for tool, names in arguments.items()}


def test_every_argument_of_every_mapped_builtin_is_classified_with_a_reason():
    assert oe.unclassified_arguments(_schemas()) == []
    assert set(RECORDED_ARGUMENTS) == set(oe.ARGUMENT_CLASSES)
    for tool, classes in oe.ARGUMENT_CLASSES.items():
        for name, (kind, detail) in classes.items():
            assert kind in ("path", "mapped", "irrelevant") and detail.strip(), (tool, name)
            if kind == "irrelevant":
                assert len(detail.split()) >= 3, f"{tool}.{name}: an irrelevant argument is justified in a sentence"
    assert {tool for tool in oe.ARGUMENT_CLASSES} <= set(oe.BUILTIN_TOOLS)


def test_the_inventory_check_fails_for_a_tool_or_argument_it_does_not_classify():
    changed = oe.unclassified_arguments(_schemas({**RECORDED_ARGUMENTS, "read": ["path", "newarg"]}))
    assert sorted(changed) == ["read.limit (stale)", "read.newarg", "read.offset (stale)"]
    assert oe.unclassified_arguments(_schemas({**RECORDED_ARGUMENTS, "newtool": ["a"]})) == ["newtool"]
    assert oe.unclassified_arguments(_schemas({"patch": ["patchText"], "probe_tool": ["a"]})) == ["probe_tool"]
    assert oe.unclassified_arguments(_schemas({"patch": ["patchText"], "probe_tool": ["a"]}),
                                     plugin=frozenset({"probe_tool"})) == []
    retyped = _schemas()
    retyped["read"]["properties"]["path"] = {"type": "array"}
    assert oe.unclassified_arguments(retyped) == ["read.path (type)"]
    required = _schemas()
    required["read"]["required"] = ["path", "offset"]
    assert oe.unclassified_arguments(required) == ["read (required)"]


def test_no_irrelevant_argument_decides_where_or_what_a_tool_reads_writes_or_runs():
    named = {"path", "workdir", "url", "command", "code", "content", "oldString", "newString", "pattern", "query",
             "prompt", "agent", "questions", "id"}
    for tool, classes in oe.ARGUMENT_CLASSES.items():
        assert not [n for n, (kind, _) in classes.items() if kind == "irrelevant" and n in named], tool


def test_an_argument_nobody_classified_refuses_the_call(tmp_path):
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    data = _call(tmp_path, "write", {"path": "x", "content": "c", "newlocation": "/etc/y"})
    verdict = json.loads(_event(tmp_path, "tool.execute.before", data, [row]).stdout)
    assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: argument ")
    assert "newlocation" in verdict["reason"]
    assert not Path(recorded).exists()


def test_claude_input_maps_each_class(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/h")
    assert oe.claude_input("read", {"path": "a", "offset": 1, "limit": 2}, "/d") == {
        "file_path": "/d/a", "offset": 1, "limit": 2}
    assert oe.claude_input("edit", {"path": "~/a", "oldString": "o", "newString": "n", "replaceAll": True},
                           "/d") == {"file_path": "/h/a", "old_string": "o", "new_string": "n",
                                                "replace_all": True}
    assert oe.claude_input("glob", {"pattern": "*", "hidden": True, "limit": 3}, "/d") == {"pattern": "*", "path": None}
    assert oe.claude_input("shell", {"command": "c", "workdir": "x", "timeout": 5}, "/d") == {"command": "c"}
    assert oe.claude_input("shell", {"command": "c", "background": True}, "/d") == {
        "command": "c", "run_in_background": True}
    assert oe.claude_input("probesrv_touch", {"a": 1}, "/d") == {"a": 1}
    assert oe.run_directory("shell", {"command": "c", "workdir": "x"}, "/d") == "/d/x"
    assert oe.run_directory("read", {"path": "x", "workdir": "y"}, "/d") == "/d"
    assert oe.run_directory("shell", {"workdir": "~//x"}, "/d", strict=False) == "/d"
    with pytest.raises(oe.UnresolvablePath):
        oe.run_directory("shell", {"workdir": "~//x"}, "/d")
    with pytest.raises(oe.UnclassifiedArgument):
        oe.claude_input("read", {"path": "a", "extra": 1}, "/d")
    assert oe.claude_input("read", {"path": "a", "extra": 1}, "/d", strict=False) == {"file_path": "/d/a"}


def test_configured_mcp_server_tool_reaches_its_rows(tmp_path):
    row, recorded = _record_rows(tmp_path, "PreToolUse", "mcp__probesrv__.*")
    data = {"tool": "probesrv_touch", "sessionID": "ses_m", "id": "call_m", "input": {"a": 1}}
    proc = _event(tmp_path, "tool.execute.before", data, [row], servers=["probesrv"])
    assert json.loads(proc.stdout)["decision"] == "allow"
    (payload,) = _recorded(recorded)
    assert payload["tool_name"] == "mcp__probesrv__touch" and payload["tool_input"] == {"a": 1}


def test_missing_script_makes_event_exit_two(tmp_path):
    row = {"event": "PreToolUse", "script": str(tmp_path / "absent.py"), "timeout_s": 5}
    proc = _event(tmp_path, "tool.execute.before", _fixture(tmp_path, "shell_before.json"), [row])
    assert proc.returncode == 2 and proc.stderr.strip() == f"missing-script: {tmp_path / 'absent.py'}"


def test_shipped_bridge_has_no_inert_switch(tmp_path):
    denier = _script(tmp_path, "deny_row.py", DENIER)
    row = {"event": "PreToolUse", "matcher": "Bash", "script": str(denier), "timeout_s": 20}
    data = _fixture(tmp_path, "shell_before.json")
    proc = _event(tmp_path, "tool.execute.before", data, [row], PROBE_INERT="1", AGENT_GATE_INERT="1")
    assert json.loads(proc.stdout)["decision"] == "deny"
    for path in (BRIDGE, SCRIPTS / "lib" / "opencode_events.py", SHIM_DIR / "agent-gates.ts"):
        assert "inert" not in path.read_text(encoding="utf-8").lower(), path.name


# --- the tool-name mapping and the parity table -----------------------------------------------------

def _table_path_ids():
    return {p for row in _table()["row"] for p in row.get("paths", [])}


def test_every_path_mapped_or_disabled():
    ids = _table_path_ids()
    assert ids == set(oe.PATH_TOOL_NAMES), "the table's path ids and the mapping differ"
    plugin = frozenset(oe.PLUGIN_TOOLS_OF_PATHS)
    servers = frozenset({"probesrv", "probecm"})
    for path_id, tool in {**oe.PATH_TOOL_NAMES, **oe.FAMILY_TOOL_PATHS}.items():
        if path_id in oe.REFUSED_PATHS:
            assert oe.REFUSED_PATHS[path_id].strip() and tool in oe.REFUSED_TOOLS
            continue
        assert oe.claude_tool(tool, plugin, servers) is not None, f"{path_id}: tool {tool} has no Claude name"
    assert oe.claude_tool("probesrv_touch", servers=servers) == "mcp__probesrv__touch"
    assert oe.claude_tool("probe_tool", frozenset({"probe_tool"})) == "plugin__probe_tool"
    assert oe.claude_tool("probecm_touch", servers=servers) == "mcp__probecm__touch"


def test_every_denying_row_matcher_hit_or_switched_off():
    plugin = frozenset(oe.PLUGIN_TOOLS_OF_PATHS)
    servers = frozenset({"probesrv", "probecm"})
    mapped = {oe.claude_tool(tool, plugin, servers) for pid, tool in oe.PATH_TOOL_NAMES.items()
              if pid not in oe.REFUSED_PATHS}
    for row in _table()["row"]:
        if not hook_parity.is_denying(row["event"]) or row.get("opencode") == hook_parity.NO_MECHANISM:
            continue
        matcher = row.get("matcher")
        if not matcher:
            continue
        assert any(re.fullmatch(matcher, name) for name in mapped if name), \
            f"{row['script']}: matcher {matcher!r} is hit by no mapped tool"


def test_plugin_dir_main_names_ts_file():
    package = json.loads((SHIM_DIR / "package.json").read_text(encoding="utf-8"))
    assert package["main"] == "agent-gates.ts" and (SHIM_DIR / package["main"]).is_file()
    assert package["exports"] == {".": "./agent-gates.ts"}


def test_shim_registers_named_mechanisms():
    text = (SHIM_DIR / "agent-gates.ts").read_text(encoding="utf-8")
    for needle in ('ctx.tool.hook("execute.before"', 'ctx.tool.hook("execute.after"',
                   'ctx.session.hook("prompt"', 'ctx.session.hook("experimental.idle"',
                   'ctx.shell.hook("create.before"', "ctx.event.subscribe("):
        assert needle in text, needle
    result = _shim_registration()
    assert {"tool.execute.before", "tool.execute.after", "session.prompt", "session.experimental.idle",
            "shell.create.before", "event"} <= set(result)


def test_shim_registers_exactly_editor_tools(tmp_path):
    """E1: the shim's ``ctx.tool.transform`` offers exactly ``EDITOR_TOOLS``'s ids as tools — no more, no
    fewer — so a family sees the gated editor and nothing beyond it."""
    result = _shim(tmp_path, [])
    assert set(result["tools"]) == set(oe.EDITOR_TOOLS)


def _shim_registration():
    import tempfile

    with tempfile.TemporaryDirectory() as raw:
        return set(_shim(Path(raw), [])["hooks"])


# --- the shim: shell prefix, credential gate, idle cap ----------------------------------------------

def test_tool_before_prefixes_shell_command_with_session_id(tmp_path):
    session = "ses_q'uote"
    command = 'printf %s "$AGENTCTL_HARNESS_SESSION_ID"'
    step = {"hook": "tool.execute.before",
            "input": {"tool": "shell", "sessionID": session, "id": "call_s", "input": {"command": command}}}
    result = _shim(tmp_path, [step])
    assert result["results"][0]["threw"] is None
    prefixed = result["results"][0]["input"]["input"]["command"]
    assert prefixed.startswith("export AGENTCTL_HARNESS_SESSION_ID=") and prefixed.endswith(f"; {command}")
    ran = subprocess.run(["bash", "-c", prefixed], capture_output=True, text=True, env=_env(tmp_path))
    assert ran.stdout == session


def test_engine_session_binds_opencode_session_id(tmp_path):
    session = "ses_engine1"
    step = {"hook": "tool.execute.before",
            "input": {"tool": "shell", "sessionID": session, "id": "call_e", "input": {"command": "true"}}}
    prefixed = _shim(tmp_path, [step])["results"][0]["input"]["input"]["command"]
    cli = SCRIPTS / "agentctl-cli.py"
    command = f"{prefixed} && {shlex.quote(sys.executable)} {shlex.quote(str(cli))} start --session eng-oc --task t"
    env = _env(tmp_path, AGENTCTL_RUNTIME_HOST="opencode", CLAUDE_CODE_SESSION_ID="claude-inherited")
    ran = subprocess.run(["bash", "-c", command], capture_output=True, text=True, env=env, cwd=tmp_path, timeout=300)
    assert ran.returncode == 0, ran.stderr[-600:]
    binding = tmp_path / "home" / "agentctl" / "engine-session-bindings" / f"{session}.json"
    assert [e["session"] for e in json.loads(binding.read_text(encoding="utf-8"))["driven"]] == ["eng-oc"]
    assert not (tmp_path / "home" / "agentctl" / "engine-session-bindings" / "claude-inherited.json").exists()


def test_engine_binding_reads_shadow_transcript(tmp_path, monkeypatch):
    from agentctl import cli, store

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "oc"))
    monkeypatch.setattr(store, "DEFAULT_ROOT", tmp_path / "home" / "agentctl" / "state")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("AGENTCTL_OWN_SESSION", raising=False)
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    monkeypatch.setenv("AGENTCTL_HARNESS_SESSION_ID", "ses_shadow")
    assert cli.main(["start", "--session", "eng-sh", "--task", "t"]) == 0
    state = store.FileStateStore(tmp_path / "home" / "agentctl" / "state").load("eng-sh")
    assert [b["root_session_id"] for b in state.host_binds] == ["ses_shadow"]
    assert engine_session_binding.harness_sessions_driving("eng-sh") == ["ses_shadow"]
    shadow = oe.shadow_transcript_path(tmp_path / "oc", "ses_shadow")
    assert engine_session_binding.transcript_for_session("eng-sh") is None
    oe.append_transcript(shadow, [{"type": "user"}])
    assert engine_session_binding.transcript_for_session("eng-sh") == shadow


def test_detect_host_from_runtime_marker(monkeypatch):
    from agentctl import runtime_host

    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    assert runtime_host.detect_host() == "opencode"
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "other")
    assert runtime_host.detect_host() != "opencode"


def test_runtime_marker_beats_inherited_claude_session():
    env = {"AGENTCTL_RUNTIME_HOST": "opencode", "CLAUDE_CODE_SESSION_ID": "claude-id",
           "AGENTCTL_HARNESS_SESSION_ID": "ses_oc"}
    assert engine_session_binding.harness_session_id(env) == "ses_oc"
    env.pop("AGENTCTL_RUNTIME_HOST")
    assert engine_session_binding.harness_session_id(env) == "claude-id"


def test_linked_child_payload_session_is_own_session(tmp_path):
    row, recorded = _record_rows(tmp_path, "UserPromptSubmit")
    data = _fixture(tmp_path, "prompt.json")
    data["sessionID"] = "ses_c"
    transcripts = tmp_path / "oc" / "state" / "transcripts"
    child = _event(tmp_path, "session.prompt", data, [row], AGENTCTL_OWN_SESSION="U-child")
    assert child.returncode == 0, child.stderr
    assert _recorded(recorded)[0]["session_id"] == "U-child"
    assert (transcripts / "U-child.jsonl").is_file() and not (transcripts / "ses_c.jsonl").exists()
    Path(recorded).unlink()
    root = _event(tmp_path, "session.prompt", data, [row])
    assert root.returncode == 0, root.stderr
    assert _recorded(recorded)[0]["session_id"] == "ses_c" and (transcripts / "ses_c.jsonl").is_file()


def test_shadow_transcript_is_claude_format(tmp_path):
    row, _ = _record_rows(tmp_path, "UserPromptSubmit")
    data = _fixture(tmp_path, "prompt.json")
    assert _event(tmp_path, "session.prompt", data, [row]).returncode == 0
    lines = _recorded(tmp_path / "oc" / "state" / "transcripts" / f"{data['sessionID']}.jsonl")
    assert lines[0]["type"] == "user" and lines[0]["sessionId"] == data["sessionID"]
    assert lines[0]["message"]["content"][0] == {"type": "text", "text": data["prompt"]["text"]}


def _text_data(text="the final answer", session="ses_t", ordinal=0, message=None):
    return {"sessionID": session, "assistantMessageID": message or f"msg_{ordinal}", "ordinal": ordinal, "text": text}


def test_text_event_appends_assistant_text_record(tmp_path):
    proc = _event(tmp_path, "session.text.ended", _text_data(), [])
    assert proc.returncode == 0, proc.stderr
    answer = json.loads(proc.stdout)
    assert answer["decision"] == "allow" and answer["context"] == [] and answer["script"] == ""
    (record,) = _recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl")
    assert record["type"] == "assistant" and record["sessionId"] == "ses_t"
    assert record["message"] == {"role": "assistant", "content": [{"type": "text", "text": "the final answer"}]}
    blank = _event(tmp_path, "session.text.ended", _text_data(text="  \n", ordinal=1), [])
    assert blank.returncode == 0 and len(_recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl")) == 1


def test_text_event_runs_no_hook_rows(tmp_path):
    rows = []
    for hook_event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionStart"):
        row, recorded = _record_rows(tmp_path, hook_event)
        rows.append(row)
    proc = _event(tmp_path, "session.text.ended", _text_data(), rows)
    assert proc.returncode == 0, proc.stderr
    assert not recorded.exists()
    assert (tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl").is_file()
    assert not (tmp_path / "oc" / "state" / "rows-snapshots").exists()


def test_delivered_final_text_found_after_text_event(tmp_path):
    from lib import transcript_turns

    prompt = _fixture(tmp_path, "prompt.json")
    path = tmp_path / "oc" / "state" / "transcripts" / f"{prompt['sessionID']}.jsonl"
    assert _event(tmp_path, "session.prompt", prompt, []).returncode == 0
    assert _event(tmp_path, "session.text.ended", _text_data("essence of the plan", prompt["sessionID"]),
                  []).returncode == 0
    assert transcript_turns.delivered_final_texts(path) == []
    assert _event(tmp_path, "session.prompt", prompt, []).returncode == 0
    ((text, stamp),) = transcript_turns.delivered_final_texts(path)
    assert text == "essence of the plan" and stamp is not None


def test_text_followed_by_a_tool_call_is_not_the_delivered_final_text(tmp_path):
    from lib import transcript_turns

    prompt = _fixture(tmp_path, "prompt.json")
    path = tmp_path / "oc" / "state" / "transcripts" / f"{prompt['sessionID']}.jsonl"
    call = {**_fixture(tmp_path, "read_before.json"), "sessionID": prompt["sessionID"]}
    assert _event(tmp_path, "session.prompt", prompt, []).returncode == 0
    assert _event(tmp_path, "session.text.ended", _text_data("before the call", prompt["sessionID"]),
                  []).returncode == 0
    assert _event(tmp_path, "tool.execute.before", call, []).returncode == 0
    assert _event(tmp_path, "session.prompt", prompt, []).returncode == 0
    assert transcript_turns.delivered_final_texts(path) == []
    assert _event(tmp_path, "session.text.ended", _text_data("after the call", prompt["sessionID"], ordinal=1),
                  []).returncode == 0
    assert _event(tmp_path, "session.prompt", prompt, []).returncode == 0
    ((text, stamp),) = transcript_turns.delivered_final_texts(path)
    assert text == "after the call" and stamp is not None


def test_repeated_text_event_writes_one_record(tmp_path):
    path = tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl"
    for _ in range(2):
        assert _event(tmp_path, "session.text.ended", _text_data(), []).returncode == 0
    assert len(_recorded(path)) == 1
    assert _event(tmp_path, "session.text.ended", _text_data(ordinal=1), []).returncode == 0
    assert _event(tmp_path, "session.text.ended", _text_data(session="ses_other"), []).returncode == 0
    assert len(_recorded(path)) == 2
    assert len(_recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_other.jsonl")) == 1


def test_text_key_is_the_message_and_the_ordinal_together(tmp_path):
    path = tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl"
    for ordinal in (0, 1):
        assert _event(tmp_path, "session.text.ended", _text_data(ordinal=ordinal, message="msg_a"), []).returncode == 0
    assert len(_recorded(path)) == 2
    for message in ("msg_b", "msg_c"):
        assert _event(tmp_path, "session.text.ended", _text_data(ordinal=0, message=message), []).returncode == 0
    assert len(_recorded(path)) == 4


def test_redacting_a_call_without_an_id_touches_no_record(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "/x"}}]}}) + "\n", encoding="utf-8")
    assert oe.redact_transcript_call(path, None) is False
    (record,) = _recorded(path)
    assert record["message"]["content"][0]["input"] == {"file_path": "/x"}


def _credentials(tmp_path, as_directory=True):
    secrets = (tmp_path / "secrets").resolve()
    secrets.mkdir(exist_ok=True)
    target = secrets if as_directory else secrets / "cred.json"
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / "opencode.local.toml").write_text(
        f'{oe.SETTINGS_CREDENTIAL_KEY} = {json.dumps(str(target))}\n', encoding="utf-8")
    return secrets


def test_credential_paths_command_reads_per_machine_setting(tmp_path):
    home = (tmp_path / "home").resolve()
    plain = _bridge(tmp_path, ["credential-paths"])
    integration = (tmp_path / "oc").resolve()
    base = [str(integration / "data" / "opencode" / "auth.json"), str(integration / "state" / "transcripts"),
            str(integration / "state" / "rows-snapshots"), str(integration / "spawns"),
            str(home / "opencode.local.toml")]
    assert json.loads(plain.stdout) == base
    secrets = _credentials(tmp_path, as_directory=False)
    configured = _bridge(tmp_path, ["credential-paths"])
    assert json.loads(configured.stdout) == [*base, str(secrets / "cred.json")]
    assert oe.credential_paths(Path("/i"), Path("/h"), None) == (
        Path("/i/data/opencode/auth.json"), Path("/i/state/transcripts"), Path("/i/state/rows-snapshots"),
        Path("/i/spawns"), Path("/h/opencode.local.toml"))
    assert oe.credential_paths(Path("/i"), Path("/h"), "/c/key")[-1] == Path("/c/key")


def _grep_before(path, call="call_g"):
    return {"hook": "tool.execute.before",
            "input": {"tool": "grep", "sessionID": "ses_g", "id": call, "input": {"pattern": "x", "path": str(path)}}}


def test_grep_gate_refuses_credential_path(tmp_path):
    secrets = _credentials(tmp_path)
    auth = tmp_path.resolve() / "oc" / "data" / "opencode" / "auth.json"
    paths = [secrets, secrets / "nested" / "cred.json", auth, tmp_path.resolve() / "home" / "opencode.local.toml"]
    result = _shim(tmp_path, [_grep_before(p, f"call_{i}") for i, p in enumerate(paths)])
    for path, step in zip(paths, result["results"]):
        assert step["threw"] == f"deny: agent-gates credential path: {path}"
    refusals = [e for e in _gate_log(tmp_path) if e["at"] == "refusal"]
    assert len(refusals) == len(paths) and all(e["reason"] == "credential path" for e in refusals)
    relative = _shim(tmp_path, [_grep_before("secrets", "call_rel")])
    assert relative["results"][0]["threw"] == f"deny: agent-gates credential path: {secrets}"


GREP_TEXT = "Found 3 matches\n{ok}:\n  Line 1: fine\n{secret}:\n  Line 2: SECRET-TOKEN-1\n  Line 3: SECRET-TOKEN-2"


def _grep_after(text, ok, secret, call="call_ga"):
    return {"hook": "tool.execute.after",
            "input": {"tool": "grep", "sessionID": "ses_g", "id": call, "status": "completed",
                      "input": {"pattern": "x", "path": str(ok.parent)},
                      "result": {"output": text, "content": [{"type": "text", "text": text}], "metadata": {}}}}


def test_grep_gate_filters_credential_blocks_and_recounts(tmp_path):
    secrets = _credentials(tmp_path)
    ok = tmp_path.resolve() / "ok" / "a.txt"
    secret = secrets / "cred.json"
    text = GREP_TEXT.format(ok=ok, secret=secret)
    result = _shim(tmp_path, [_grep_after(text, ok, secret)])
    filtered = result["results"][0]["input"]["result"]["content"][0]["text"]
    assert filtered == f"Found 1 matches\n{ok}:\n  Line 1: fine"
    assert result["results"][0]["threw"] is None
    assert [e for e in _gate_log(tmp_path) if e["at"] == "grep-filter"][0]["removed_blocks"] == 1


def test_grep_gate_unfiltered_text_absent_from_shadow_transcript_and_logs(tmp_path):
    secrets = _credentials(tmp_path)
    ok = tmp_path.resolve() / "ok" / "a.txt"
    row, recorded = _record_rows(tmp_path, "PostToolUse", "Grep")
    rows_file = _rows(tmp_path, [row])
    text = GREP_TEXT.format(ok=ok, secret=secrets / "cred.json")
    _shim(tmp_path, [_grep_after(text, ok, secrets / "cred.json")], AGENT_GATE_EXTRA_ROWS=str(rows_file),
          RECORD_FILE=str(recorded))
    payload = Path(recorded).read_text(encoding="utf-8")
    assert "Line 1: fine" in payload and "SECRET-TOKEN" not in payload
    transcript = (tmp_path / "oc" / "state" / "transcripts" / "ses_g.jsonl").read_text(encoding="utf-8")
    assert "Line 1: fine" in transcript and "SECRET-TOKEN" not in transcript
    assert "SECRET-TOKEN" not in (tmp_path / "gates.log").read_text(encoding="utf-8")
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.name not in ("scenario.json", "extra-rows.toml"):
            assert "SECRET-TOKEN" not in path.read_text(encoding="utf-8", errors="ignore"), path.name


def test_grep_gate_leaves_ordinary_grep_untouched(tmp_path):
    _credentials(tmp_path)
    ok = tmp_path.resolve() / "ok" / "a.txt"
    other = tmp_path.resolve() / "ok" / "b.txt"
    text = f"Found 2 matches\n{ok}:\n  Line 1: fine\n{other}:\n  Line 4: also fine\n\n(Results truncated)"
    result = _shim(tmp_path, [_grep_after(text, ok, other), {
        "hook": "tool.execute.after",
        "input": {"tool": "grep", "sessionID": "ses_g", "id": "c2", "input": {"path": str(ok.parent)},
                  "result": {"output": "No matches", "content": [{"type": "text", "text": "No matches"}]}}}])
    first, second = (r["input"]["result"]["content"][0]["text"] for r in result["results"])
    assert first.encode() == text.encode() and second == "No matches"


def _link(tmp_path, name, target):
    link = tmp_path / name
    link.symlink_to(target, target_is_directory=True)
    return link


def test_grep_gate_compares_real_paths_through_a_symlinked_directory(tmp_path):
    secrets = _credentials(tmp_path)
    link = _link(tmp_path, "link", secrets)
    paths = [link, link / "cred.json", link / "not-yet-created" / "x.json"]
    result = _shim(tmp_path, [_grep_before(p, f"call_{i}") for i, p in enumerate(paths)])
    assert all(step["threw"].startswith("deny: agent-gates credential path: ") for step in result["results"])


def test_grep_gate_compares_real_paths_through_a_symlinked_agent_home(tmp_path):
    real_home, real_oc = tmp_path / "realhome", tmp_path / "realoc"
    real_home.mkdir()
    (real_oc / "data" / "opencode").mkdir(parents=True)
    home_link, oc_link = _link(tmp_path, "homelink", real_home), _link(tmp_path, "oclink", real_oc)
    paths = [home_link / "opencode.local.toml", real_home / "opencode.local.toml",
             oc_link / "data" / "opencode" / "auth.json", real_oc / "data" / "opencode" / "auth.json"]
    result = _shim(tmp_path, [_grep_before(p, f"call_{i}") for i, p in enumerate(paths)],
                   CLAUDE_CONFIG_DIR=str(home_link), AGENT_OPENCODE_HOME=str(oc_link))
    assert all(step["threw"].startswith("deny: agent-gates credential path: ") for step in result["results"])


def _leaky_result(text):
    return {"output": text, "content": [{"type": "text", "text": text}], "metadata": {"preview": text, "n": 3},
            "title": text}


UNRECOGNISED_SHAPES = {
    "other-header": "Found 2 results\n{ok}:\n  Line 1: fine\n{secret}:\n  Line 2: SECRET-TOKEN-1",
    "no-header": "{secret}:\n  Line 2: SECRET-TOKEN-1",
    "relative-path-line": "Found 2 matches\n{ok}:\n  Line 1: fine\nsecrets/cred.json:\n  Line 2: SECRET-TOKEN-1",
    "note-inside-refused-block": ("Found 3 matches\n{ok}:\n  Line 1: fine\n{secret}:\n  Line 2: SECRET-TOKEN-1\n"
                                  "(continued)\n  Line 3: SECRET-TOKEN-2\n  Line 4: SECRET-TOKEN-3"),
}


@pytest.mark.parametrize("shape", sorted(UNRECOGNISED_SHAPES))
def test_grep_filter_fails_closed_for_a_root_above_a_credential(tmp_path, shape):
    secrets = _credentials(tmp_path)
    ok = tmp_path.resolve() / "ok" / "a.txt"
    text = UNRECOGNISED_SHAPES[shape].format(ok=ok, secret=secrets / "cred.json")
    step = _grep_after(text, ok, secrets / "cred.json")
    step["input"]["input"]["path"] = str(tmp_path)
    step["input"]["result"] = _leaky_result(text)
    row, recorded = _record_rows(tmp_path, "PostToolUse", "Grep")
    result = _shim(tmp_path, [step], AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])), RECORD_FILE=str(recorded))
    assert "SECRET-TOKEN" not in json.dumps(result["results"][0]["input"]["result"])
    assert "SECRET-TOKEN" not in Path(recorded).read_text(encoding="utf-8")
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.name not in ("scenario.json", "extra-rows.toml"):
            assert "SECRET-TOKEN" not in path.read_text(encoding="utf-8", errors="ignore"), path.name


def test_grep_filter_covers_output_and_metadata_not_only_content(tmp_path):
    secrets = _credentials(tmp_path)
    ok = tmp_path.resolve() / "ok" / "a.txt"
    text = GREP_TEXT.format(ok=ok, secret=secrets / "cred.json")
    step = _grep_after(text, ok, secrets / "cred.json")
    step["input"]["result"] = _leaky_result(text)
    result = _shim(tmp_path, [step])["results"][0]["input"]["result"]
    assert "SECRET-TOKEN" not in json.dumps(result)
    assert result["output"] == result["content"][0]["text"] == f"Found 1 matches\n{ok}:\n  Line 1: fine"
    assert result["metadata"]["n"] == 3


def test_grep_filter_leaves_an_unrecognised_shape_alone_when_no_credential_is_below_the_root(tmp_path):
    _credentials(tmp_path)
    ok = tmp_path.resolve() / "ok" / "a.txt"
    text = "Found 2 results\nanything"
    step = _grep_after(text, ok, ok)
    step["input"]["result"] = _leaky_result(text)
    result = _shim(tmp_path, [step])["results"][0]["input"]["result"]
    assert result == _leaky_result(text)


def test_grep_path_resolves_against_the_session_directory_not_the_process_cwd(tmp_path):
    secrets = _credentials(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    row, recorded = _record_rows(tmp_path, "PreToolUse", "Grep")
    steps = [_grep_before("secrets", "call_dir"), _grep_before("fine", "call_ok")]
    result = _shim(tmp_path, steps, location=str(tmp_path.resolve()), cwd=elsewhere,
                   AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])), RECORD_FILE=str(recorded))
    assert result["results"][0]["threw"] == f"deny: agent-gates credential path: {secrets}"
    assert result["results"][1]["threw"] is None
    assert _recorded(recorded)[-1]["cwd"] == str(tmp_path.resolve())


def test_grep_path_resolves_against_each_sessions_own_directory(tmp_path):
    secrets = _credentials(tmp_path)
    inside, outside = tmp_path.resolve(), (tmp_path / "other").resolve()
    outside.mkdir()
    steps = [{"hook": "tool.execute.before",
              "input": {"tool": "grep", "sessionID": sid, "id": f"call_{sid}", "input": {"pattern": "x", "path": "secrets"}}}
             for sid in ("ses_in", "ses_out")]
    result = _shim(tmp_path, steps, location=str(outside), sessions={"ses_in": str(inside), "ses_out": str(outside)})
    assert result["results"][0]["threw"] == f"deny: agent-gates credential path: {secrets}"
    assert result["results"][1]["threw"] is None
    assert [g["sessionID"] for g in result["sessionGets"]] == ["ses_in", "ses_out"]


UNKNOWN_DIRECTORY = "the directory its session runs in is unknown, so no path or command can be placed"


@pytest.mark.parametrize("options", [{"no_session_get": True}, {"session_get_throws": True},
                                     {"sessions": {"another-session": "/x"}}])
def test_every_tool_call_is_refused_when_the_session_directory_cannot_be_had(tmp_path, options):
    """Neither the setup directory nor this process's is the session's under ``opencode serve``: when the lookup
    fails, a path- or cwd-dependent call of the session is refused (absolute paths and shell calls too), the
    reason is logged, and no row runs."""
    _credentials(tmp_path)
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    calls = [("grep", {"pattern": "x", "path": "secrets"}), ("grep", {"pattern": "x", "path": str(tmp_path / "fine")}),
             ("read", {"path": str(tmp_path / "fine")}), ("shell", {"command": "true"})]
    steps = [{"hook": "tool.execute.before", "input": {"tool": tool, "sessionID": "ses_g", "id": f"c{i}", "input": args}}
             for i, (tool, args) in enumerate(calls)]
    result = _shim(tmp_path, steps, AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])), RECORD_FILE=str(recorded),
                   **options)
    assert [r["threw"] for r in result["results"]] == [f"refused: directory {tool} refused: {UNKNOWN_DIRECTORY}" for tool, _ in calls]
    assert result["setupThrew"] is None and not Path(recorded).exists()
    log = _gate_log(tmp_path)
    refusals = [e for e in log if e["at"] == "refusal"]
    assert len(refusals) == len(calls) and {e["reason"] for e in refusals} == {"session directory unknown"}
    if "sessions" not in options:
        assert {e["at"] for e in log} >= {"session-directory-error"}
    assert not any(e["at"] == "session-directory-error" and "ses_g" not in e["sessionID"] for e in log)


def test_a_directory_lookup_that_never_answers_is_bounded_and_refuses_the_call(tmp_path):
    steps = [{"hook": "tool.execute.before", "input": {"tool": "read", "sessionID": "ses_slow", "id": "c0",
                                                       "input": {"path": str(tmp_path / "x")}}}]
    result = _shim(tmp_path, steps, session_get_delays=[6000], AGENT_GATE_BRIDGE_TIMEOUT_MS="1000")
    assert [r["threw"] for r in result["results"]] == [f"refused: directory read refused: {UNKNOWN_DIRECTORY}"]
    errors = [e for e in _gate_log(tmp_path) if e["at"] == "session-directory-error"]
    assert len(errors) == 1 and "timed out" in errors[0]["error"]


def test_a_failed_directory_lookup_is_not_cached_and_a_successful_one_is(tmp_path):
    steps = [{"hook": "tool.execute.before", "input": {"tool": "read", "sessionID": "ses_a", "id": f"c{i}",
                                                       "input": {"path": str(tmp_path / "x")}}} for i in range(3)]
    result = _shim(tmp_path, steps, sessions={"ses_b": str(tmp_path.resolve())})
    assert all(r["threw"] for r in result["results"]) and len(result["sessionGets"]) == 3
    steps = [{**step, "input": {**step["input"], "sessionID": "ses_b"}} for step in steps]
    result = _shim(tmp_path, steps, sessions={"ses_b": str(tmp_path.resolve())})
    assert [r["threw"] for r in result["results"]] == [None, None, None] and len(result["sessionGets"]) == 1


def test_setup_without_a_location_directory_fails_the_marker(tmp_path):
    _shim(tmp_path, [], location="")
    marker = _marker(tmp_path)
    assert marker["status"] == "failed" and "ctx.location.directory is absent at setup" in marker["failures"]
    _shim(tmp_path, [], location="relative/dir")
    assert _marker(tmp_path)["status"] == "failed"


def test_session_directory_is_not_the_process_cwd_when_nothing_is_known(tmp_path):
    secrets = _credentials(tmp_path)
    result = _shim(tmp_path, [_grep_before("secrets")], location="", cwd=tmp_path, no_session_get=True)
    assert result["results"][0]["threw"] != f"deny: agent-gates credential path: {secrets}"
    assert UNKNOWN_DIRECTORY in result["results"][0]["threw"]


def test_a_tilde_rooted_grep_on_a_credential_directory_is_refused_and_marked_risky(tmp_path):
    """The shim's search root follows the bridge's resolver: ``~`` is the home directory, so a grep rooted at
    it, or at a credential directory below it, is refused, and a grep above a credential path is risky."""
    home = tmp_path / "homedir"
    (home / ".secrets").mkdir(parents=True)
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / "opencode.local.toml").write_text(
        f'{oe.SETTINGS_CREDENTIAL_KEY} = {json.dumps(str((home / ".secrets").resolve()))}\n', encoding="utf-8")
    env = {"HOME": str(home)}
    refused = _shim(tmp_path, [_grep_before("~/.secrets", "c1"), _grep_before("~/.secrets/x/y", "c2")], **env)
    assert [r["threw"] for r in refused["results"]] == [f"deny: agent-gates credential path: {home.resolve()}/.secrets",
                                                        f"deny: agent-gates credential path: {home.resolve()}/.secrets/x/y"]
    text = f"Found 1 matches\n{home.resolve()}/.secrets/cred:\n  Line 1: SECRET-TOKEN-1"
    step = {"hook": "tool.execute.after", "input": {"tool": "grep", "sessionID": "ses_g", "id": "c3",
                                                    "input": {"pattern": "x", "path": "~"},
                                                    "result": {"output": text, "content": [{"type": "text", "text": text}]}}}
    risky = _shim(tmp_path, [step], **env)
    assert "SECRET-TOKEN" not in json.dumps(risky["results"][0]["input"]["result"])
    plain = _shim(tmp_path, [_grep_before("~", "c4"), _grep_before("~//x", "c5"), _grep_before("$HOME/.secrets", "c6")],
                  **env)
    assert [r["threw"] is None for r in plain["results"]] == [True, False, True]
    assert plain["results"][1]["threw"].startswith("refused: path-form grep refused: its search path is in a form")
    assert [e["reason"] for e in _gate_log(tmp_path) if e["at"] == "refusal"] == [
        "credential path", "credential path", "search path not resolvable"]


def _after_with(tmp_path, result_value, root, call="call_s"):
    return {"hook": "tool.execute.after",
            "input": {"tool": "grep", "sessionID": "ses_g", "id": call, "input": {"pattern": "x", "path": str(root)},
                      "result": result_value}}


SECRET_SHAPES = {
    "object-output": lambda t: {"output": {"text": t, "list": [t]}, "content": [{"type": "text", "text": t}]},
    "numeric-and-null-fields": lambda t: {"output": None, "content": [{"type": "text", "text": t}], "metadata": {"n": 3, "p": None, "q": t}},
    "content-not-an-array": lambda t: {"output": t, "content": {"type": "text", "text": t}},
    "content-string": lambda t: {"output": t, "content": t},
    "extra-part-fields": lambda t: {"output": t, "content": [{"type": "text", "text": t, "preview": t, "data": {"x": [t]}},
                                                          {"type": "resource", "resource": {"text": t}}, t, None]},
    "string-result": lambda t: t,
    "deep-nesting": lambda t: {"output": t, "metadata": {"a": {"b": {"c": {"d": [t]}}}}},
}


@pytest.mark.parametrize("shape", sorted(SECRET_SHAPES))
def test_grep_filter_leaves_no_secret_in_any_field_under_a_risky_root(tmp_path, shape):
    secrets = _credentials(tmp_path)
    secret_text = f"Found 1 matches\n{secrets / 'cred.json'}:\n  Line 1: SECRET-TOKEN-1"
    row, recorded = _record_rows(tmp_path, "PostToolUse", "Grep")
    step = _after_with(tmp_path, SECRET_SHAPES[shape](secret_text), tmp_path)
    result = _shim(tmp_path, [step], AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])), RECORD_FILE=str(recorded))
    assert result["results"][0]["threw"] is None
    assert "SECRET-TOKEN" not in json.dumps(result["results"][0]["input"]["result"])
    assert "SECRET-TOKEN" not in Path(recorded).read_text(encoding="utf-8")
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.name not in ("scenario.json", "extra-rows.toml"):
            assert "SECRET-TOKEN" not in path.read_text(encoding="utf-8", errors="ignore"), path.name


def test_exact_zero_hit_text_passes_under_a_risky_root_but_other_unrecognised_text_does_not(tmp_path):
    _credentials(tmp_path)
    exact = {"output": "No matches found", "content": [{"type": "text", "text": "No matches found"}], "metadata": {}}
    other = {"output": "No matches found\nNOTE-X", "content": [{"type": "text", "text": "No matches found\nNOTE-X"}]}
    result = _shim(tmp_path, [_after_with(tmp_path, exact, tmp_path, "c1"), _after_with(tmp_path, other, tmp_path, "c2")])
    first, second = (r["input"]["result"] for r in result["results"])
    assert first == {"output": "No matches found", "content": [{"type": "text", "text": "No matches found"}], "metadata": {}}
    assert "NOTE-X" not in json.dumps(second)


def test_bridge_verdict_without_a_decision_refuses_a_pre_tool_event(tmp_path):
    silent = _script(tmp_path, "silent-bridge.py", "import sys\nif sys.argv[1:2] == ['event']:\n    print('{}')\nelse:\n    print('[]' if sys.argv[1] == 'credential-paths' else '5')\n")
    steps = [{"hook": "tool.execute.before", "input": {"tool": "read", "id": "c1", "sessionID": "s",
                                                       "input": {"path": str(tmp_path / "x")}}}]
    result = _shim(tmp_path, steps, AGENT_GATE_BRIDGE=str(silent))
    assert result["results"][0]["threw"] == "refused: gate-setup the gate bridge answered no decision"


def test_a_bridge_that_does_not_answer_in_time_refuses_the_call(tmp_path):
    hanging = _script(tmp_path, "hanging-bridge.py",
                      "import sys, time\nif sys.argv[1:2] == ['event']:\n    time.sleep(60)\n"
                      "else:\n    print('[]' if sys.argv[1] == 'credential-paths' else '5')\n")
    steps = [{"hook": "tool.execute.before", "input": {"tool": "read", "id": "c1", "sessionID": "s",
                                                       "input": {"path": str(tmp_path / "x")}}}]
    started = time.monotonic()
    result = _shim(tmp_path, steps, AGENT_GATE_BRIDGE=str(hanging), AGENT_GATE_BRIDGE_TIMEOUT_MS="1500")
    assert time.monotonic() - started < 30
    threw = result["results"][0]["threw"]
    assert threw.startswith("refused: gate-setup ") and "timed out" in threw, threw


def _marker(tmp_path):
    return json.loads((tmp_path / "setup.marker").read_text(encoding="utf-8"))


def test_unwritable_log_does_not_unload_the_gates(tmp_path):
    step = {"hook": "tool.execute.before", "input": {"tool": "opencode_session_move", "id": "c1", "sessionID": "s"}}
    result = _shim(tmp_path, [step], AGENT_GATE_LOG=str(tmp_path / "no-such-dir" / "gates.log"))
    assert result["setupThrew"] is None and "tool.execute.before" in result["hooks"]
    assert result["results"][0]["threw"] == "refused: refused-tool opencode_session_move is denied by the agent gates"
    assert _marker(tmp_path) == {"status": "ok", "failures": []}


PROBE_BRIDGE = ("import json, os, sys\n"
                "with open(os.environ['PROBE_FILE'], 'a') as out:\n"
                "    out.write(json.dumps({'isolated': sys.flags.isolated, 'executable': sys.executable}) + '\\n')\n"
                "if sys.argv[1:2] == ['event']:\n    print('{\"decision\": \"allow\"}')\n"
                "else:\n    print('[]' if sys.argv[1] == 'credential-paths' else '5')\n")


@pytest.mark.parametrize("configured", ["link", "path-name"])
def test_the_shim_runs_the_bridge_isolated_with_the_interpreter_it_resolved_once_at_load(tmp_path, configured):
    """The interpreter is the real path of the configured file (or of the first ``python3`` on the launch
    environment's PATH), and the bridge runs with ``-I``."""
    probe = _script(tmp_path, "probe-bridge.py", PROBE_BRIDGE)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    link = bin_dir / "python3"
    link.symlink_to(os.path.realpath(sys.executable))
    more = {"AGENT_GATE_PYTHON": str(link)} if configured == "link" else {"AGENT_GATE_PYTHON": "python3",
                                                                          "PATH": str(bin_dir)}
    steps = [{"hook": "tool.execute.before", "input": {"tool": "read", "id": "c1", "sessionID": "s",
                                                       "input": {"path": str(tmp_path / "x")}}}]
    result = _shim(tmp_path, steps, AGENT_GATE_BRIDGE=str(probe), PROBE_FILE=str(tmp_path / "probe.jsonl"), **more)
    assert result["setupThrew"] is None and result["results"][0]["threw"] is None
    seen = _recorded(tmp_path / "probe.jsonl")
    assert seen, "the bridge was never started"
    assert {(entry["isolated"], entry["executable"]) for entry in seen} == {(1, os.path.realpath(sys.executable))}


def test_missing_interpreter_never_attempts_either_bridge_spawn(tmp_path):
    if NODE is None:
        pytest.skip("node is not installed")
    shim = _script(tmp_path, "subject.mjs", (SHIM_DIR / "agent-gates.ts").read_text(encoding="utf-8")
                   + "\nexport { bridgeValue, runBridge };\n")
    driver = _script(tmp_path, "no-spawn.mjs", """
import assert from 'node:assert/strict';
import cp from 'node:child_process';
import { syncBuiltinESMExports } from 'node:module';
import { pathToFileURL } from 'node:url';
const calls = [];
for (const name of ['spawn', 'spawnSync']) {
  cp[name] = () => { calls.push(name); throw new Error('unexpected process creation'); };
}
syncBuiltinESMExports();
const subject = await import(pathToFileURL(process.argv[2]).href);
assert.throws(() => subject.bridgeValue('credential-paths'), /interpreter unavailable/);
const result = await subject.runBridge(['event', 'tool.execute.before'], {});
assert.notEqual(result.code, 0);
assert.match(result.err, /interpreter unavailable/);
assert.deepEqual(calls, []);
""")
    proc = subprocess.run([NODE, str(driver), str(shim)], cwd=tmp_path, capture_output=True, text=True,
                          env=_env(tmp_path, AGENT_GATE_PYTHON=str(tmp_path / "missing-python")),
                          timeout=30)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("which", ["bridge", "python"])
def test_unreachable_bridge_refuses_tool_calls_and_fails_the_setup_marker(tmp_path, which):
    missing = {"bridge": {"AGENT_GATE_BRIDGE": str(tmp_path / "missing-bridge.py")},
               "python": {"AGENT_GATE_PYTHON": str(tmp_path / "missing-python")}}[which]
    steps = [{"hook": "tool.execute.before", "input": {"tool": "read", "id": "c1", "sessionID": "s",
                                                       "input": {"path": str(tmp_path / "x")}}}]
    result = _shim(tmp_path, steps, **missing)
    assert result["setupThrew"] is None and "tool.execute.before" in result["hooks"]
    assert "did not set up" in result["results"][0]["threw"]
    marker = _marker(tmp_path)
    assert marker["status"] == "failed" and marker["failures"][0].startswith("bridge: ")


def test_failure_to_register_any_before_hook_is_a_failed_marker_not_a_throw(tmp_path):
    result = _shim(tmp_path, [], failing=["tool.execute.before"])
    assert result["setupThrew"] is None
    marker = _marker(tmp_path)
    assert marker["status"] == "failed"
    assert any("no refusing hook could be registered" in f for f in marker["failures"])


def test_failed_shell_hook_registration_fails_the_marker_and_refuses_shell(tmp_path):
    steps = [{"hook": "tool.execute.before", "input": {"tool": "shell", "id": "c1", "sessionID": "s",
                                                       "input": {"command": "true"}}}]
    result = _shim(tmp_path, steps, failing=["shell.create.before"])
    assert result["setupThrew"] is None and result["results"][0]["threw"].startswith("refused: gate-setup shell is refused")
    marker = _marker(tmp_path)
    assert marker["status"] == "failed" and marker["failures"][0].startswith("shell.create.before: ")


def test_marker_is_ok_when_every_registration_succeeds(tmp_path):
    _shim(tmp_path, [])
    assert _marker(tmp_path) == {"status": "ok", "failures": []}


def test_bridge_failure_on_the_turn_end_event_ends_the_turn(tmp_path):
    """Deliberate parity with Claude Code's Stop hook: a Stop hook that fails to run does not hold the
    turn; only a hook that answers block continues it."""
    broken = tmp_path / "extra-rows.toml"
    broken.write_text("[[row\n", encoding="utf-8")
    steps = [{"hook": "session.experimental.idle", "input": {"sessionID": "ses_i", "background": []}}]
    result = _shim(tmp_path, steps, AGENT_GATE_EXTRA_ROWS=str(broken))
    assert result["results"][0]["threw"] is None and result["synthetic"] == []
    assert [e["at"] for e in _gate_log(tmp_path)
            if e["at"] not in ("loaded", "idle-entry", "idle-source-read")] == ["bridge-error"]


def test_idle_counter_caps_continues(tmp_path):
    blocker = _script(tmp_path, "block.py", BLOCKER)
    rows_file = _rows(tmp_path, [{"event": "Stop", "script": str(blocker), "timeout_s": 20}])
    steps = [{"hook": "session.experimental.idle", "input": {"sessionID": "ses_i", "background": []}}
             for _ in range(oe.IDLE_MAX_CONTINUES + 3)]
    result = _shim(tmp_path, steps, AGENT_GATE_EXTRA_ROWS=str(rows_file))
    assert len(result["synthetic"]) == oe.IDLE_MAX_CONTINUES
    assert all(s["sessionID"] == "ses_i" and s["text"] == "hold-reason" for s in result["synthetic"])
    kinds = [e["at"] for e in _gate_log(tmp_path)]
    assert kinds.count("idle-continued") == oe.IDLE_MAX_CONTINUES and kinds.count("idle-cap") == 3
    assert json.loads(_bridge(tmp_path, ["idle-cap"]).stdout) == oe.IDLE_MAX_CONTINUES


SEES_TEXT = (
    "import json, os, sys\n"
    "payload = json.load(sys.stdin)\n"
    "try:\n"
    "    seen = open(payload['transcript_path'], encoding='utf-8').read()\n"
    "except OSError:\n"
    "    seen = ''\n"
    "with open(os.environ['RECORD_FILE'], 'a') as out:\n"
    "    out.write(json.dumps({'event': payload['hook_event_name'], 'has_text': 'ANNOUNCED' in seen}) + '\\n')\n"
)


def test_shim_awaits_text_forward_before_verdict(tmp_path):
    reader = _script(tmp_path, "sees_text.py", SEES_TEXT)
    rows_file = _rows(tmp_path, [{"event": "Stop", "script": str(reader), "timeout_s": 20}])
    announced = {"type": "session.text.ended", "data": _text_data("ANNOUNCED answer", "ses_x")}
    steps = [{"hook": "event", "input": announced, "nowait": True, "settleMs": 50},
             {"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}]
    result = _shim(tmp_path, steps, session_get_delays=[800, 0], AGENT_GATE_EXTRA_ROWS=str(rows_file),
                   RECORD_FILE=str(tmp_path / "seen.jsonl"))
    assert [s["threw"] for s in result["results"]] == [None, None]
    assert _recorded(tmp_path / "seen.jsonl") == [{"event": "Stop", "has_text": True}]
    assert len(result["sessionGets"]) >= 2
    kinds = [e["at"] for e in _gate_log(tmp_path)]
    assert "bridge-error" not in kinds and "forward-error" not in kinds


def _context_messages(text, message="msg_ctx_0", ordinal=0):
    """A ctx.session.context message list (user message, then a stop-finished assistant message) whose
    content[ordinal] is the given text part; earlier slots (if any) are filled with an irrelevant tool part, as
    on 2.3.2 an assistant message's content holds tool parts before its final text."""
    content = [{"type": "tool", "id": f"t{i}", "state": {"status": "completed"}} for i in range(ordinal)]
    content.append({"type": "text", "text": text})
    return [{"id": "msg_ctx_user", "type": "user", "content": []},
            {"id": message, "type": "assistant", "finish": "stop", "content": content}]


def test_shim_idle_reads_last_text_from_the_session(tmp_path):
    """No session.text.ended ever reaches the subscription (no "event" step at all): only the idle hook's own
    ctx.session.context read can put the text in the transcript before the Stop row runs."""
    reader = _script(tmp_path, "sees_text.py", SEES_TEXT)
    rows_file = _rows(tmp_path, [{"event": "Stop", "script": str(reader), "timeout_s": 20}])
    messages = _context_messages("ANNOUNCED source-read answer", message="msg_ctx_1", ordinal=1)
    steps = [{"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}]
    result = _shim(tmp_path, steps, session_context={"ses_x": messages}, AGENT_GATE_EXTRA_ROWS=str(rows_file),
                   RECORD_FILE=str(tmp_path / "seen.jsonl"))
    assert [s["threw"] for s in result["results"]] == [None]
    assert _recorded(tmp_path / "seen.jsonl") == [{"event": "Stop", "has_text": True}]
    records = [r for r in _recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_x.jsonl") if r["type"] != "attachment"]
    (record,) = records
    assert record["message"]["content"] == [{"type": "text", "text": "ANNOUNCED source-read answer"}]
    reads = [e for e in _gate_log(tmp_path) if e["at"] == "idle-source-read"]
    assert reads == [{"at": "idle-source-read", "sessionID": "ses_x", "ok": True, "forwarded": 1}]
    kinds = [e["at"] for e in _gate_log(tmp_path)]
    assert "bridge-error" not in kinds and "forward-error" not in kinds


def test_shim_idle_source_text_is_recorded_once(tmp_path):
    """The subscription announces the same text the source read finds at idle time: the bridge's own
    de-duplication by (message id, ordinal) keeps the transcript to one record, not two. The idle hook starts
    while the announcement's own forward is still in flight, so the shim has not seen it accepted yet."""
    announced = {"type": "session.text.ended",
                 "data": _text_data("ANNOUNCED answer", "ses_x", ordinal=0, message="msg_ctx_2")}
    messages = _context_messages("ANNOUNCED answer", message="msg_ctx_2", ordinal=0)
    steps = [{"hook": "event", "input": announced, "nowait": True},
             {"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}]
    result = _shim(tmp_path, steps, session_context={"ses_x": messages},
                   RECORD_FILE=str(tmp_path / "seen.jsonl"))
    assert [s["threw"] for s in result["results"]] == [None, None]
    records = [r for r in _recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_x.jsonl") if r["type"] != "attachment"]
    assert len(records) == 1
    reads = [e for e in _gate_log(tmp_path) if e["at"] == "idle-source-read"]
    assert reads == [{"at": "idle-source-read", "sessionID": "ses_x", "ok": True, "forwarded": 1}]
    kinds = [e["at"] for e in _gate_log(tmp_path)]
    assert "bridge-error" not in kinds and "forward-error" not in kinds


def test_shim_idle_source_read_skips_texts_already_accepted(tmp_path):
    """Each forward starts a bridge process: a second turn end over the same session history resends nothing
    the bridge already accepted, so a long session does not pay one process per past text at every turn end."""
    messages = _context_messages("EARLIER answer", message="msg_ctx_3", ordinal=0)
    idle = {"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}
    result = _shim(tmp_path, [idle, idle], session_context={"ses_x": messages},
                   RECORD_FILE=str(tmp_path / "seen.jsonl"))
    assert [s["threw"] for s in result["results"]] == [None, None]
    reads = [e["forwarded"] for e in _gate_log(tmp_path) if e["at"] == "idle-source-read"]
    assert reads == [1, 0]
    records = [r for r in _recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_x.jsonl") if r["type"] != "attachment"]
    assert len(records) == 1


def test_shim_idle_source_read_failure_keeps_todays_path(tmp_path):
    """A source read that throws never refuses or holds the turn: it is logged and the idle hook runs its
    existing path exactly as if the read had not been attempted."""
    steps = [{"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}]
    result = _shim(tmp_path, steps, session_context_throws=True)
    assert [s["threw"] for s in result["results"]] == [None]
    reads = [e for e in _gate_log(tmp_path) if e["at"] == "idle-source-read"]
    assert len(reads) == 1 and reads[0]["sessionID"] == "ses_x" and reads[0]["ok"] is False
    assert "refused" in reads[0]["error"]
    assert [e["at"] for e in _gate_log(tmp_path)] == ["loaded", "idle-entry", "idle-source-read"]


def test_shim_idle_entry_carries_a_stamp(tmp_path):
    before_ms = time.time() * 1000
    steps = [{"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}]
    result = _shim(tmp_path, steps)
    assert [s["threw"] for s in result["results"]] == [None]
    entries = [e for e in _gate_log(tmp_path) if e.get("at") == "idle-entry"]
    assert len(entries) == 1
    assert entries[0]["sessionID"] == "ses_x"
    stamp = entries[0]["t"]
    assert isinstance(stamp, (int, float)) and stamp >= before_ms - 1000


def _decided_step(tmp_path, decided):
    if decided == "PreToolUse":
        return {"hook": "tool.execute.before", "input": {"tool": "read", "id": "c1", "sessionID": "ses_x",
                                                         "input": {"path": str(tmp_path / "x")}}}
    if decided == "UserPromptSubmit":
        return {"hook": "session.prompt", "input": {**_fixture(tmp_path, "prompt.json"), "sessionID": "ses_x"}}
    return {"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}


@pytest.mark.parametrize("iterator", [False, True], ids=["callback", "iterator"])
@pytest.mark.parametrize("decided", ["PreToolUse", "UserPromptSubmit", "Stop"])
def test_every_deciding_hook_waits_for_what_was_announced_before_it(tmp_path, decided, iterator):
    """A slow ``session.created`` forward, then the text, then a decision whose row reads the transcript: the text
    is in it when the row of any deciding hook runs, and the session's start was forwarded before the text."""
    reader = _script(tmp_path, "sees_text.py", SEES_TEXT)
    rows_file = _rows(tmp_path, [{"event": e, "script": str(reader), "timeout_s": 20}
                                 for e in ("SessionStart", decided)])
    steps = [{"hook": "event", "input": {"type": "session.created", "data": {"sessionID": "ses_x"}},
              "nowait": True, "settleMs": 50},
             {"hook": "event", "input": {"type": "session.text.ended", "data": _text_data("ANNOUNCED answer", "ses_x")},
              "nowait": True, "settleMs": 50},
             _decided_step(tmp_path, decided)]
    result = _shim(tmp_path, steps, session_get_delays=[800], iterator=iterator,
                   AGENT_GATE_EXTRA_ROWS=str(rows_file), RECORD_FILE=str(tmp_path / "seen.jsonl"))
    assert [s["threw"] for s in result["results"]] == [None, None, None]
    if iterator:
        assert len(result["pulls"]) == 2 and result["pulls"][1] < 600, "the loop waited for a forward before reading on"
    assert {e["event"]: e["has_text"] for e in _recorded(tmp_path / "seen.jsonl")} == {"SessionStart": False,
                                                                                      decided: True}
    kinds = [e["at"] for e in _gate_log(tmp_path)]
    assert "bridge-error" not in kinds and "forward-error" not in kinds


def _refused_then_text_transcript(tmp_path, refusal, tool="read", **more):
    reader = _script(tmp_path, "sees_text.py", SEES_TEXT)
    rows_file = _rows(tmp_path, [{"event": "Stop", "script": str(reader), "timeout_s": 20}])
    call = {"tool": tool, "id": "c9", "sessionID": "ses_x", "input": {"path": str(tmp_path / "x"), "secret": "VALUE"}}
    steps = [{"hook": "event", "input": {"type": "session.text.ended", "data": _text_data("ANNOUNCED answer", "ses_x")}},
             {"hook": "tool.execute.before", "input": call},
             {"hook": "session.experimental.idle", "input": {"sessionID": "ses_x", "background": []}}]
    result = _shim(tmp_path, steps, **{"AGENT_GATE_EXTRA_ROWS": str(rows_file), "RECORD_FILE": str(tmp_path / "seen.jsonl"),
                                       **more})
    assert result["results"][1]["threw"] and result["results"][1]["threw"].startswith(refusal)
    return _recorded(tmp_path / "oc" / "state" / "transcripts" / "ses_x.jsonl")


@pytest.mark.parametrize("case", ["denied-by-name", "directory-unknown", "bridge-failure"])
def test_a_call_refused_outside_the_bridge_still_stands_in_the_transcript_after_the_text(tmp_path, case):
    from lib import transcript_turns

    if case == "denied-by-name":
        records = _refused_then_text_transcript(tmp_path, "refused: refused-tool", tool="opencode_worktree_create")
    elif case == "directory-unknown":
        records = _refused_then_text_transcript(tmp_path, "refused: directory", location="", no_session_get=True)
    else:
        broken = tmp_path / "broken-rows.toml"
        broken.write_text("[[row\n", encoding="utf-8")
        records = _refused_then_text_transcript(tmp_path, "refused: gate-setup", AGENT_GATE_EXTRA_ROWS=str(broken))
    said = [record for record in records if record["type"] != "attachment"]  # the turn end adds its boundary
    blocks = [part for record in said for part in record["message"]["content"]]
    assert [b["type"] for b in blocks] == ["text", "tool_use"]
    assert blocks[1]["id"] == "c9" and blocks[1]["input"] == {} and blocks[1]["refused"] is True
    assert "VALUE" not in json.dumps(records)
    path = tmp_path / "oc" / "state" / "transcripts" / "ses_x.jsonl"
    assert _event(tmp_path, "session.prompt", {**_fixture(tmp_path, "prompt.json"), "sessionID": "ses_x"},
                  []).returncode == 0
    assert transcript_turns.delivered_final_texts(path) == []


def test_refused_call_event_does_not_duplicate_a_call_the_bridge_already_recorded(tmp_path):
    call = _fixture(tmp_path, "read_before.json")
    denier = _script(tmp_path, "denier.py", DENIER)
    row = {"event": "PreToolUse", "script": str(denier), "timeout_s": 20}
    assert _event(tmp_path, "tool.execute.before", call, [row]).returncode == 0
    path = tmp_path / "oc" / "state" / "transcripts" / f"{call['sessionID']}.jsonl"
    before = _recorded(path)
    assert _event(tmp_path, "tool.refused", {"sessionID": call["sessionID"], "id": call["id"],
                                             "tool": call["tool"]}, []).returncode == 0
    assert _recorded(path) == before
    assert before[-1]["message"]["content"][0]["refused"] is True
    assert _event(tmp_path, "tool.refused", {"sessionID": call["sessionID"], "id": "other", "tool": "read"},
                  []).returncode == 0
    assert [r["message"]["content"][0]["id"] for r in _recorded(path)] == [call["id"], "other"]


# --- the adapter probe phase -------------------------------------------------------------------------

def _adapter():
    from opencode_probe import adapter
    from opencode_probe.adapter import c_a4, shared_a

    return adapter, c_a4, shared_a


def _tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_inert_install_targets_one_config_dir(tmp_path):
    adapter, _, shared = _adapter()
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("untouched", encoding="utf-8")
    before = _tree(other)
    target = tmp_path / "config"
    target.mkdir()
    installed = adapter.install_inert_shim(target)
    assert Path(installed).resolve().is_relative_to(target.resolve())
    assert _tree(other) == before
    assert {p.name for p in Path(installed).iterdir()} == {"agent-gates.ts", "package.json"}
    shipped = (SHIM_DIR / "agent-gates.ts").read_text(encoding="utf-8").split("\n")
    inert = (Path(installed) / "agent-gates.ts").read_text(encoding="utf-8").split("\n")
    changed = [i for i, (a, b) in enumerate(zip(shipped, inert)) if a != b]
    assert len(shipped) == len(inert) and len(changed) == 2
    assert all(shipped[i].rstrip().endswith((shared.REFUSE_MARK, shared.HOLD_MARK)) for i in changed)
    assert not _tree(tmp_path / "config").keys() - {f"agent-gates/{n}" for n in ("agent-gates.ts", "package.json")}


def test_adapter_subject_files_cover_routed_hooks():
    adapter, _, _ = _adapter()
    subject = set(adapter.SUBJECT_FILES)
    routed = {r["script"] for r in _table()["row"] if r.get("opencode") != hook_parity.NO_MECHANISM}
    assert routed
    for script in routed:
        assert f"scripts/{script}" in subject, script
    for path in subject:
        assert (REPO / path).is_file(), path
    for needed in ("integrations/opencode/plugin/agent-gates.ts", "integrations/opencode/plugin/package.json",
                   "scripts/opencode-gate-bridge.py", "scripts/lib/opencode_events.py",
                   "integrations/opencode/parity.toml", "scripts/lib/engine_session_binding.py",
                   "scripts/agentctl/runtime_host.py"):
        assert needed in subject, needed


def _stop_rows_exempt(table, exempt):
    for row in table["row"]:
        if row["event"] == "Stop":
            row["exempt"] = {"reason": "synthetic: no idle hook", "covers_gap": "synthetic gap"} if exempt else None
            if not exempt:
                row.pop("exempt")
            row["opencode"] = hook_parity.NO_MECHANISM if exempt else row["opencode"]
    return table


def test_a4_absent_implies_stop_rows_exempt(monkeypatch):
    adapter, c_a4, shared = _adapter()
    table = _table()
    stops = [r["script"] for r in table["row"] if r["event"] == "Stop"]
    assert stops and shared.stop_rows_not_exempt(table) == stops
    exempt = _stop_rows_exempt(_table(), True)
    assert shared.stop_rows_not_exempt(exempt) == []
    findings = hook_parity.check_rows(exempt, hook_parity.installer_rows(), strict=True)
    assert [f.line() for f in findings] == []
    monkeypatch.setattr(c_a4, "p4_entry", lambda state: {"status": "absent", "evidence": {"synthetic": True}})
    absent = c_a4.run(_Ctx())
    assert absent["status"] == "fail" and absent["evidence"]["stop_rows_not_exempt"] == stops
    monkeypatch.setattr(hook_parity, "load_table", lambda path: exempt)
    assert c_a4.run(_Ctx())["status"] == "absent"


class _Ctx:
    state = None
    inert = False
    binary = None

    def harness(self):
        raise AssertionError("A4 must not start a run when P4 is absent")


def test_a4_branch_follows_p4(monkeypatch, tmp_path):
    adapter, c_a4, _ = _adapter()
    from opencode_probe import core, record

    pinned = c_a4.p4_entry(core.state_dir())
    if pinned is None:
        pytest.skip("the machine-local probe state holds no pinned mechanisms record")
    assert pinned["status"] == record.PASS
    assert c_a4.REST_ON_PLUGIN_DENY is True
    monkeypatch.setattr(c_a4, "p4_entry", lambda state: {"status": "pass", "evidence": {}})

    class Stop(Exception):
        pass

    class Ctx(_Ctx):
        def harness(self):
            raise Stop

    with pytest.raises(Stop):
        c_a4.run(Ctx())


def test_adapter_phase_declares_its_cases():
    from opencode_probe import core

    phase = core.get_phase("adapter")
    infos = {c.case_id: c for c in core.phase_cases(phase)}
    assert phase.anchor == "A1" and set(infos) == {"A1", "A2", "A3", "A3b", "A3d", "A4", "A5", "A6", "A7", "A8"}
    assert (infos["A1"].k7, infos["A2"].k7, infos["A4"].k7, infos["A7"].k7) == (True, True, False, False)
    assert not infos["A7"].rests_on_plugin_deny
    assert (infos["A5"].k7, infos["A6"].k7, infos["A8"].k7) == (True, True, True)
    assert all(infos[name].k7 for name in ("A3", "A3b", "A3d"))
    assert infos["A1"].rests_on_plugin_deny and infos["A4"].rests_on_plugin_deny and infos["A6"].rests_on_plugin_deny
    assert infos["A3d"].rests_on_plugin_deny and infos["A8"].rests_on_plugin_deny
    assert not infos["A2"].rests_on_plugin_deny and not infos["A5"].rests_on_plugin_deny
    assert not infos["A3"].rests_on_plugin_deny and not infos["A3b"].rests_on_plugin_deny


def test_a7_text_probe_records_the_assistant_texts_the_transcript_holds(tmp_path):
    from opencode_probe.adapter import c_a7, shared_a

    transcript = tmp_path / "t.jsonl"
    transcript.write_text("\n".join(json.dumps(r) for r in (
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "go"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "said"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "c"}]}})) + "\n",
        encoding="utf-8")
    mark = tmp_path / c_a7.MARK
    for name, path in (("PreToolUse", transcript), ("Stop", tmp_path / "no-transcript.jsonl")):
        done = subprocess.run([sys.executable, str(shared_a.TEXT_PROBE)], capture_output=True, text=True,
                              input=json.dumps({"hook_event_name": name, "tool_name": "AskUserQuestion",
                                                "transcript_path": str(path)}),
                              env={**os.environ, "ADAPTER_TEXT_MARK": str(mark)})
        assert done.returncode == 0, done.stderr
    marks = c_a7._marks(tmp_path)
    assert [m["texts"] for m in marks] == [["said"], []]
    assert c_a7._held(marks, "PreToolUse", "said") == (True, True)
    assert c_a7._held(marks, "Stop", "said") == (True, False)
    assert c_a7._held(marks, "Other", "said") == (False, False)


def test_adapter_record_with_a4_absent_pins_in_a_scratch_copy(tmp_path):
    """A synthetic record (every entry says so) with P4 absent: A4 absent is accepted (its case is
    not K7), the pin is written into the scratch copy only, and check-record then passes."""
    from opencode_probe import core, record

    scratch = tmp_path / "repo" / "scripts" / "opencode_probe"
    shutil.copytree(core.PROBE_DIR, scratch, ignore=shutil.ignore_patterns("__pycache__"))
    repo_pin = (core.PROBE_DIR / core.PIN_NAME).read_bytes()
    phase = core.get_phase("adapter", scratch)
    for rel in phase.subject_files:
        (tmp_path / "repo" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(core.REPO_ROOT / rel, tmp_path / "repo" / rel)
    pin = core.read_pin(scratch)
    state = tmp_path / "state"
    run_dir = record.new_record_dir(state)
    cases = {}
    for case_id, status in (("A1", record.PASS), ("A2", record.PASS), ("A3", record.PASS), ("A3b", record.PASS),
                            ("A3d", record.PASS), ("A4", record.ABSENT), ("A5", record.PASS), ("A6", record.PASS),
                            ("A7", record.PASS), ("A8", record.PASS)):
        cases[case_id] = {"status": status, "evidence": {"synthetic": True, "p4": "absent"}}
    (run_dir / "events").mkdir()
    root = state / "runs" / "root.synthetic"
    meta = json.dumps({"src": "meta", "run": "r1", "root": str(root), "env_paths": {"HOME": str(root / "home")}})
    for case_id in cases:
        (run_dir / "events" / f"{case_id}.jsonl").write_text(meta + "\n", encoding="utf-8")
    record.write_record(run_dir, pin["version"], "adapter", core.phase_hash(phase, scratch), cases)
    assert record.check_phase(state, phase, require_pass=True, case_ids=None, probe_dir=scratch), \
        "before pinning, check-record must refuse"
    assert record.pin_record(state, phase, scratch) == []
    assert record.check_phase(state, phase, require_pass=True, case_ids=None, probe_dir=scratch) == []
    assert "adapter" in core.read_pin(scratch)["last_pass"]
    assert (core.PROBE_DIR / core.PIN_NAME).read_bytes() == repo_pin


# --- refusals, rows snapshot, project config, config directory ----------------------------------------

def _verdict(proc):
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


def _bridge_env_without(tmp_path, args, stdin, drop=(), **more):
    env = _env(tmp_path, **more)
    for name in drop:
        env.pop(name, None)
    return subprocess.run([sys.executable, str(BRIDGE), *args], input=stdin, capture_output=True, text=True,
                          env=env, cwd=tmp_path, timeout=300)


def _shell(tmp_path, **more):
    return _call(tmp_path, "shell", {"command": "true"}, **more)


def test_unclassified_tool_or_argument_refused(tmp_path):
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    path = str(tmp_path / "f.txt")
    for tool, args in (("write", {"path": path, "content": "x", "bogus": 1}),
                       ("shell", {"command": "true", "workdirs": "/"}),
                       ("read", {"path": path, "offset": 1, "surprise": True})):
        verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row]))
        assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: argument "), verdict
    verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, "nosuchtool", {}), [row]))
    assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: unclassified ")
    assert not Path(recorded).exists(), "no row ran for a refused call"


@pytest.mark.parametrize("tool, args", [
    ("write", {"path": "{p}"}), ("write", {"content": "x"}), ("write", {"path": "{p}", "content": 5}),
    ("edit", {"path": "{p}", "oldString": "a"}), ("edit", {"path": "{p}", "oldString": "a", "newString": None}),
    ("shell", {}), ("shell", {"command": ["true"]}), ("read", {"path": 7}),
])
def test_required_argument_absent_or_wrong_type_refused(tmp_path, tool, args):
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    args = {k: (str(tmp_path / "f") if v == "{p}" else v) for k, v in args.items()}
    verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row]))
    assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: "), verdict
    assert not Path(recorded).exists()


def test_refusal_reason_names_source(tmp_path):
    """A refusal the bridge makes reads ``refused: <class> ...``; a hook's deny reads ``deny: <script> ...``."""
    denier = _script(tmp_path, "deny_row.py", DENIER)
    deny_row = {"event": "PreToolUse", "matcher": "Bash", "script": str(denier), "timeout_s": 20}
    hooked = _verdict(_event(tmp_path, "tool.execute.before", _shell(tmp_path), [deny_row]))
    assert hooked["decision"] == "deny" and hooked["reason"].startswith("deny: deny_row.py ")
    assert hooked["script"] == "deny_row.py"
    refused = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, "patch", {}), [deny_row]))
    assert refused["reason"].startswith("refused: refused-tool ") and refused["script"] == "opencode-gate-bridge"
    for cls in oe.REFUSAL_CLASSES:
        assert oe.refusal_reason(cls, "x") == f"refused: {cls} x"
    assert oe.hook_deny_reason("s.py", "r") == "deny: s.py r"


def test_unknown_directory_event_refused(tmp_path):
    """A before-event that names no directory is refused whatever the tool; an unclassified tool is reported as
    such first, and an after-event with no directory is not a call to refuse."""
    data = {"tool": "read", "sessionID": "ses_nd", "id": "c1", "input": {"path": "x"}}
    verdict = _verdict(_bridge(tmp_path, ["event", "tool.execute.before"], json.dumps(data)))
    assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: directory ")
    verdict = _verdict(_bridge(tmp_path, ["event", "tool.execute.before"],
                               json.dumps({**data, "tool": "nosuchtool"})))
    assert verdict["reason"].startswith("refused: unclassified ")
    verdict = _verdict(_bridge(tmp_path, ["event", "tool.execute.after"],
                               json.dumps({**data, "output": {"output": "ok"}})))
    assert verdict["decision"] == "allow"


def test_project_config_off_or_refused(tmp_path):
    data = _shell(tmp_path)
    ok = _verdict(_bridge_env_without(tmp_path, ["event", "tool.execute.before"], json.dumps(data)))
    assert ok["decision"] == "allow", ok
    for drop, more in (((oe.PROJECT_CONFIG_OFF_ENV,), {}),
                       ((), {oe.PROJECT_CONFIG_PRECEDENCE_ENV: "1"})):
        for event, payload in (("tool.execute.before", data),
                               ("session.prompt", {"sessionID": "ses_t", "prompt": {"text": "go"}})):
            verdict = _verdict(_bridge_env_without(tmp_path, ["event", event], json.dumps(payload), drop=drop,
                                                   **more))
            assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: project-config "), (
                event, drop, more, verdict)
        after = _verdict(_bridge_env_without(tmp_path, ["event", "tool.execute.after"],
                                             json.dumps({**data, "output": {"output": "ok"}}), drop=drop, **more))
        assert after["decision"] == "allow", "an event that cannot refuse a call is not refused"


@pytest.mark.parametrize("more", [{oe.PROJECT_CONFIG_OFF_ENV: "0"}, {oe.PROJECT_CONFIG_PRECEDENCE_ENV: "1"}])
def test_shim_refuses_every_tool_call_when_project_config_is_not_off(tmp_path, more):
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    calls = [("read", {"path": str(tmp_path / "fine")}), ("shell", {"command": "true"})]
    steps = [{"hook": "tool.execute.before", "input": {"tool": tool, "sessionID": "ses_p", "id": f"c{i}", "input": args}}
             for i, (tool, args) in enumerate(calls)]
    result = _shim(tmp_path, steps, AGENT_GATE_EXTRA_ROWS=str(_rows(tmp_path, [row])), RECORD_FILE=str(recorded),
                   **more)
    assert all((r["threw"] or "").startswith("refused: project-config ") for r in result["results"]), result["results"]
    assert not Path(recorded).exists()


def test_prompt_of_a_session_whose_directory_is_unknown_is_refused_by_bridge_and_shim(tmp_path):
    row, recorded = _record_rows(tmp_path, "UserPromptSubmit")
    rows = str(_rows(tmp_path, [row]))
    data = {"sessionID": "ses_nd", "prompt": {"text": "go"}}
    verdict = _verdict(_bridge(tmp_path, ["event", "session.prompt"], json.dumps(data), AGENT_GATE_EXTRA_ROWS=rows,
                               RECORD_FILE=str(recorded)))
    assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: directory "), verdict
    result = _shim(tmp_path, [{"hook": "session.prompt", "input": data}], location="", cwd=tmp_path,
                   no_session_get=True, AGENT_GATE_EXTRA_ROWS=rows, RECORD_FILE=str(recorded))
    assert result["results"][0]["threw"].startswith("refused: directory "), result["results"]
    assert not Path(recorded).exists(), "no row is run in another directory"


def test_turn_end_of_a_session_whose_directory_is_unknown_runs_no_row_and_does_not_hold_the_turn(tmp_path):
    """A turn end has no call to refuse: as with a Stop hook that cannot run on Claude Code, the turn ends, and
    the row is not run in this process's directory instead."""
    row, recorded = _record_rows(tmp_path, "Stop")
    rows = str(_rows(tmp_path, [row]))
    data = {"sessionID": "ses_nd", "background": []}
    verdict = _verdict(_bridge(tmp_path, ["event", "experimental.idle"], json.dumps(data), AGENT_GATE_EXTRA_ROWS=rows,
                               RECORD_FILE=str(recorded)))
    assert verdict["decision"] == "allow", verdict
    result = _shim(tmp_path, [{"hook": "session.experimental.idle", "input": data}], location="", cwd=tmp_path,
                   no_session_get=True, AGENT_GATE_EXTRA_ROWS=rows, RECORD_FILE=str(recorded))
    assert result["results"][0]["threw"] is None and result["synthetic"] == []
    assert "session-directory-error" in [e["at"] for e in _gate_log(tmp_path)]
    assert not Path(recorded).exists(), "no row is run in another directory"


def test_a_write_into_a_rows_script_or_the_bridge_code_is_refused_before_any_row_runs(tmp_path):
    """The code the gates run is protected wherever it lives: the script of a row the session's rows name, the
    bridge script and the library it imports (a worktree of the repo is no canon checkout, so no canon row
    refuses there)."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    row_script = Path(row["script"])
    for path in (row_script, REPO / "scripts" / "opencode-gate-bridge.py", REPO / "scripts" / "lib" / "shell_tokens.py"):
        for tool, args in (("write", {"path": str(path), "content": "x"}),
                           ("shell", {"command": f"echo x > {path}"})):
            verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row]))
            assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: config-dir "), (path, tool)
    assert not Path(recorded).exists()


def test_the_whole_repository_the_gates_run_from_and_the_interpreter_that_runs_them_are_protected(tmp_path):
    """Any file a hook or the bridge can import, and the interpreter file itself, is refused for a write, an
    edit and a shell redirect: ``scripts/json.py`` would shadow the standard library of every hook."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    other_python = tmp_path / "other-python"
    other_python.write_text("x", encoding="utf-8")
    interpreter = os.path.realpath(sys.executable)
    cases = [(REPO / "scripts" / "json.py", {}), (REPO / "scripts" / "agentctl" / "__init__.py", {}),
             (Path(hook_parity.CORE_TABLE), {}), (Path(interpreter), {}),
             (other_python, {"AGENT_GATE_PYTHON": str(other_python)})]
    for path, env in cases:
        for tool, args in (("write", {"path": str(path), "content": "x"}),
                           ("shell", {"command": f"echo x > {path}"})):
            verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row], **env))
            assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: config-dir "), (path, tool)
    assert not Path(recorded).exists()


def test_a_hook_script_runs_without_python_environment_variables_or_the_user_site(tmp_path):
    """Hooks start with ``-E -s``, not ``-I``: ``-I`` implies ``-P``, which drops the script directory a hook
    imports its sibling ``lib`` from."""
    flags = _script(tmp_path, "flags_row.py",
                    "import json, os, sys\nsys.stdin.read()\nwith open(os.environ['RECORD_FILE'], 'a') as out:\n"
                    "    out.write(json.dumps([sys.flags.ignore_environment, sys.flags.no_user_site, sys.flags.isolated, "
                    "sys.flags.safe_path]) + '\\n')\n")
    row = {"event": "PreToolUse", "script": str(flags), "timeout_s": 20}
    _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, "read", {"path": str(tmp_path / "x")}), [row]))
    assert _recorded(tmp_path / "recorded.jsonl") == [[1, 1, 0, False]]


def test_config_dir_write_refused(tmp_path):
    """A write, an edit and a shell redirect into the session's config directory or the integration directory
    are refused before any row runs and leave the target as it was; the same calls elsewhere pass."""
    row, recorded = _record_rows(tmp_path, "PreToolUse")
    config, integration = tmp_path / "cfg", tmp_path / "oc"
    config.mkdir()
    seed = config / "seed.txt"
    seed.write_text("orig", encoding="utf-8")
    env = {oe.OPENCODE_CONFIG_DIR_ENV: str(config)}
    calls = [("write", {"path": str(config / "w.txt"), "content": "x"}, config / "w.txt"),
             ("edit", {"path": str(seed), "oldString": "orig", "newString": "changed"}, None),
             ("shell", {"command": f"echo x > {config}/s.txt"}, config / "s.txt"),
             ("write", {"path": str(integration / "plugin" / "p.ts"), "content": "x"}, integration / "plugin" / "p.ts"),
             ("shell", {"command": f"tee {integration}/state/t.txt < /dev/null"}, integration / "state" / "t.txt")]
    for tool, args, target in calls:
        verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row], **env))
        assert verdict["decision"] == "deny" and verdict["reason"].startswith("refused: config-dir "), (tool, verdict)
        assert target is None or not target.exists()
    assert seed.read_text(encoding="utf-8") == "orig" and not Path(recorded).exists()
    outside = tmp_path / "elsewhere.txt"
    for tool, args in (("write", {"path": str(outside), "content": "x"}),
                       ("shell", {"command": f"echo x > {outside}"})):
        verdict = _verdict(_event(tmp_path, "tool.execute.before", _call(tmp_path, tool, args), [row], **env))
        assert verdict["decision"] == "allow", (tool, verdict)


class _ScopeWorld:
    """A real directory tree for the shell write-scope table: ``real/cfg`` is the protected config directory,
    ``work`` the session directory, ``work/cfglink`` a link to the config directory, ``work/deep`` a link to
    ``real/deep`` (so ``deep/../cfg`` is the config directory by the shell and ``work/cfg`` by a lexical
    reading), and ``real/cfg/home`` the HOME of the table's ``~`` rows."""

    def __init__(self, tmp_path, monkeypatch):
        for name in ("real/cfg/home", "real/deep", "work"):
            (tmp_path / name).mkdir(parents=True, exist_ok=True)
        self.real = (tmp_path / "real").resolve()
        self.cfg = self.real / "cfg"
        self.work = (tmp_path / "work").resolve()
        (self.work / "cfglink").symlink_to(self.cfg)
        (self.work / "deep").symlink_to(self.real / "deep")
        self.home = self.cfg / "home"
        monkeypatch.setenv("HOME", str(self.home))
        self.environ = {oe.OPENCODE_CONFIG_DIR_ENV: str(self.cfg), "HOME": str(self.home),
                        INTEGRATION_ENV_NAME: str(tmp_path / "integration")}

    def hits(self, command, cwd=None):
        return oe.config_dir_write_targets("Bash", {"command": command.replace("CFG", str(self.cfg))},
                                           str(cwd or self.work), self.environ)


INTEGRATION_ENV_NAME = "AGENT_OPENCODE_HOME"

# The write forms the shared lexer and the two Claude hooks already read, then the three the reviewer found open.
BLOCKED_SHELL_FORMS = [
    "echo x > CFG/a", "echo x &> CFG/a", "echo x 2> CFG/a", "echo x >> CFG/a", "echo x >CFG/a",
    "sed -i s/a/b/ CFG/a", "echo x | tee CFG/a", "exec 3> CFG/a", "cat <<EOF > CFG/a\nbody\nEOF",
    "cp x cfglink/", "cp x ../real/cfg/a", "cp x ~/..", "mv x CFG/",
    "cd CFG && echo x > opencode.json", "cd CFG; echo x > opencode.json", "cd ../real/cfg && echo x > opencode.json",
    "echo x > \"$OPENCODE_CONFIG_DIR/opencode.json\"", "echo x > ${OPENCODE_CONFIG_DIR}/opencode.json",
    "cp x deep/../cfg/a",
    "echo x > $UNSET_VARIABLE/opencode.json", "cd $UNSET_VARIABLE && echo x > opencode.json",
    "echo x > $(pwd)/../real/cfg/a", "echo x > `pwd`/a", "echo x > CFG/{a,b}", "echo x > CFG/*",
    "echo 'unclosed > ok.txt",
    "echo x > $PWD/../real/cfg/a", "echo x > ${PWD}/../real/cfg/a", "echo x > $OLDPWD/a", "echo x > ~-/a",
    "echo x > /proc/self/cwd/../real/cfg/a", "echo x > /dev/fd/3", "cd /proc/self/cwd && echo x > ../real/cfg/a",
    "cp -rT x ../real", "cp -r x/. ../real", "cp -aT x ../real", "mv -T x ../real",
    "cp --recursive --no-target-directory x ../real",
]
ALLOWED_SHELL_FORMS = [
    "echo x > ok.txt", "cp x cfglink-not/ok", "cp x deep/ok", "echo $HOME", "ls CFG", "cat CFG/a > ok.txt",
    "cd work && echo x > ok.txt", "echo ${OPENCODE_CONFIG_DIR} > ok.txt", "cd deep && echo x > ok.txt",
    "echo x > $PWD/ok.txt", "echo x > /dev/null", "cp -r x ../real/", "cp -r x ../real", "cp x ../real/", "mv x ../real/y",
]


@pytest.mark.parametrize("command", BLOCKED_SHELL_FORMS)
def test_shell_write_into_the_protected_set_is_refused_in_every_form_the_hooks_resolve(tmp_path, monkeypatch, command):
    world = _ScopeWorld(tmp_path, monkeypatch)
    hits = world.hits(command)
    assert hits.protected or hits.unreadable, command
    with pytest.raises(oe.ConfigDirWrite):
        oe.require_no_config_dir_write("Bash", {"command": command.replace("CFG", str(world.cfg))},
                                       str(world.work), world.environ)


@pytest.mark.parametrize("command", ALLOWED_SHELL_FORMS)
def test_shell_write_that_stays_outside_the_protected_set_is_not_refused(tmp_path, monkeypatch, command):
    world = _ScopeWorld(tmp_path, monkeypatch)
    hits = world.hits(command)
    assert not hits.protected and not hits.unreadable, (command, hits)


def test_unexpanded_variable_is_refused_and_an_expanded_one_names_its_target(tmp_path, monkeypatch):
    world = _ScopeWorld(tmp_path, monkeypatch)
    unset = world.hits("echo x > $NOT_SET_ANYWHERE/f")
    assert not unset.protected and unset.unreadable and "$NOT_SET_ANYWHERE" in unset.unreadable[0]
    known = world.hits("echo x > $OPENCODE_CONFIG_DIR/opencode.json")
    assert known.protected == [str(world.cfg / "opencode.json")] and not known.unreadable
    unsafe = {**world.environ, oe.OPENCODE_CONFIG_DIR_ENV: str(world.cfg) + " x"}
    hits = oe.config_dir_write_targets("Bash", {"command": "echo x > $OPENCODE_CONFIG_DIR/a"}, str(world.work), unsafe)
    assert hits.unreadable, "a variable whose value holds a space is not expanded, so the target is unreadable"


def test_pwd_is_the_directory_of_the_scan_and_never_a_value_of_the_bridges_own_environment(tmp_path, monkeypatch):
    """``$PWD`` and ``$OLDPWD`` of the process that runs the bridge say nothing about the tool shell: ``$PWD`` is
    the directory the scan is in (each ``cd`` target counts), ``$OLDPWD`` is not read at all."""
    world = _ScopeWorld(tmp_path, monkeypatch)
    stale = {**world.environ, "PWD": str(tmp_path / "elsewhere"), "OLDPWD": str(world.cfg)}

    def hits(command):
        return oe.config_dir_write_targets("Bash", {"command": command}, str(world.work), stale)

    assert hits("echo x > $PWD/../real/cfg/a").protected == [str(world.cfg / "a")]
    assert hits(f"cd {world.cfg} && echo x > $PWD/a").protected == [str(world.cfg / "a")]
    oldpwd = hits("echo x > $OLDPWD/a")
    assert oldpwd.unreadable and not oldpwd.protected
    assert not hits("echo x > $PWD/ok.txt").protected and not hits("echo x > $PWD/ok.txt").unreadable


def test_only_the_names_the_session_shell_carries_unchanged_are_expanded_and_not_one_the_command_rebinds(tmp_path, monkeypatch):
    world = _ScopeWorld(tmp_path, monkeypatch)
    env = {**world.environ, "CFG_ALIAS": str(world.cfg)}

    def hits(command):
        return oe.config_dir_write_targets("Bash", {"command": command}, str(world.work), env)

    for command in ("echo x > $CFG_ALIAS/a", "HOME=/tmp/ok; echo x > $HOME/a", "export OPENCODE_CONFIG_DIR=/tmp/ok; "
                    "echo x > $OPENCODE_CONFIG_DIR/a", "for d in a b; do echo x > $d/f; done",
                    "read d; echo x > ${d}/f"):
        result = hits(command)
        assert result.unreadable and not result.protected, command
    assert hits("echo x > $HOME/a").protected == [str(world.home / "a")]


def test_a_path_under_proc_or_dev_fd_is_volatile_as_written_and_with_its_dots_applied():
    """``/proc/self/cwd`` names this process's directory, not the shell's. (A link in the session directory to
    such a path is the README's open limit.)"""
    from lib import shell_write_scope

    for path in ("/proc/self/cwd", "/proc/1/root/etc", "/dev/fd/3", "/dev/fd", "/tmp/../proc/self/cwd/a"):
        assert shell_write_scope.is_volatile(path), path
    for path in ("/dev/null", "/dev/fdx", "/tmp/proc/self", "/procx"):
        assert not shell_write_scope.is_volatile(path), path


def test_shell_scope_agrees_with_the_canon_hook_on_every_form_it_resolves(tmp_path, monkeypatch):
    """The set this gate resolves holds the path the canon-readonly hook resolves for the same command line."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("canon_ro", REPO / "scripts" / "hook-guard-canon-readonly.py")
    canon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(canon)
    world = _ScopeWorld(tmp_path, monkeypatch)
    from lib import shell_write_scope

    for command in BLOCKED_SHELL_FORMS:
        text = command.replace("CFG", str(world.cfg))
        if "$" in text or "`" in text or "{" in text or "~-" in text or "/proc/" in text or "/dev/fd/" in text:
            continue
        monkeypatch.setattr(canon, "_is_in_canon", lambda parent, path: True)
        expected = canon._canon_bash_write(text, str(world.work))
        if expected:
            assert expected in shell_write_scope.write_scope(text, str(world.work), world.environ).resolved, command


def test_write_and_edit_paths_keep_the_lexical_resolution_of_opencodes_own_tools(tmp_path, monkeypatch):
    world = _ScopeWorld(tmp_path, monkeypatch)
    inside = oe.config_dir_write_targets("Write", {"file_path": str(world.cfg / "p.ts")}, str(world.work), world.environ)
    assert inside.protected == [str(world.cfg / "p.ts")]
    outside = oe.config_dir_write_targets("Write", {"file_path": str(world.work / "p.ts")}, str(world.work),
                                          world.environ)
    assert not outside.protected


class _ProtectedWorld:
    """Every file the gates' own code or config lives in, laid out under ``tmp_path``: the config file and the
    extra-rows file named by the environment, the shim and its directory, the global plugin locations under
    ``HOME`` and ``XDG_CONFIG_HOME``, the session directory's own ``.claude`` settings, and a hook row's script."""

    def __init__(self, tmp_path, monkeypatch):
        self.home = tmp_path / "home"
        self.xdg = tmp_path / "xdg"
        self.work = tmp_path / "work"
        for directory in (self.home, self.xdg, self.work / ".claude", tmp_path / "cfg", tmp_path / "plug"):
            directory.mkdir(parents=True)
        self.config_file = tmp_path / "opencode-main.json"
        self.rows_file = tmp_path / "rows.toml"
        self.shim = tmp_path / "plug" / "agent-gates.ts"
        for path in (self.config_file, self.rows_file, self.shim):
            path.write_text("x", encoding="utf-8")
        monkeypatch.setenv("HOME", str(self.home))
        self.environ = {oe.OPENCODE_CONFIG_DIR_ENV: str(tmp_path / "cfg"), "HOME": str(self.home),
                        "XDG_CONFIG_HOME": str(self.xdg), INTEGRATION_ENV_NAME: str(tmp_path / "integration"),
                        oe.OPENCODE_CONFIG_ENV: str(self.config_file), oe.EXTRA_ROWS_ENV: str(self.rows_file)}
        self.hook = tmp_path / "hook-example.py"
        self.hook.write_text("x", encoding="utf-8")
        self.protected = {
            "OPENCODE_CONFIG file": self.config_file, "AGENT_GATE_EXTRA_ROWS file": self.rows_file,
            "the shim": self.shim, "a file beside the shim": self.shim.parent / "other.ts",
            "xdg plugin": self.xdg / "opencode" / "plugin" / "x.js",
            "xdg config": self.xdg / "opencode" / "opencode.json",
            "home .config opencode plugin": self.home / ".config" / "opencode" / "plugin" / "x.ts",
            "system directory": Path(oe.SYSTEM_CONFIG_DIR) / "plugin" / "x.js",
            "project settings": self.work / ".claude" / "settings.json",
            "project local settings": self.work / ".claude" / "settings.local.json",
            "a hook row script": self.hook,
        }
        self.free = {"home .claude data": self.home / ".claude" / "projects" / "p.jsonl",
                     "home .claude plugins (A6: absent)": self.home / ".claude" / "plugins" / "x" / "index.mjs",
                     "home .agents plugin (A6: absent)": self.home / ".agents" / "plugin" / "x.ts",
                     "project command": self.work / ".claude" / "commands" / "c.md",
                     "xdg elsewhere": self.xdg / "other-tool" / "x.json", "scratch": self.work / "notes.txt"}

    def hits(self, tool, path):
        arguments = {"file_path": str(path)} if tool != "Bash" else {"command": f"echo x > {path}"}
        return oe.config_dir_write_targets(tool, arguments, str(self.work), self.environ, directory=str(self.work),
                                           plugin_paths=(str(self.shim),), extra=(str(self.hook),))


@pytest.mark.parametrize("tool", ["Write", "Edit", "Bash"])
def test_protected_set_covers_every_file_that_loads_code_or_holds_gate_state(tmp_path, monkeypatch, tool):
    world = _ProtectedWorld(tmp_path, monkeypatch)
    missed = [name for name, path in world.protected.items() if not world.hits(tool, path).protected]
    assert missed == []
    wrongly = [name for name, path in world.free.items() if world.hits(tool, path).protected]
    assert wrongly == []


def test_project_settings_protection_uses_the_event_directory_not_claude_project_dir(tmp_path, monkeypatch):
    world = _ProtectedWorld(tmp_path, monkeypatch)
    other_project = tmp_path / "other-project"
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(other_project))
    paths = set(oe.protected_paths(world.environ, directory=str(world.work)))
    for name in ("settings.json", "settings.local.json"):
        assert str(world.work / ".claude" / name) in paths
        assert str(other_project / ".claude" / name) not in paths


def test_protected_set_covers_the_bridge_script_and_the_library_it_imports(tmp_path, monkeypatch):
    world = _ProtectedWorld(tmp_path, monkeypatch)
    bridge = REPO / "scripts" / "opencode-gate-bridge.py"
    for path in (bridge, REPO / "scripts" / "lib" / "opencode_events.py", REPO / "scripts" / "lib" / "shell_tokens.py"):
        assert world.hits("Write", path).protected, path


def test_protected_set_follows_a_link_to_a_protected_file(tmp_path, monkeypatch):
    world = _ProtectedWorld(tmp_path, monkeypatch)
    link = world.work / "alias.json"
    link.symlink_to(world.config_file)
    assert world.hits("Write", link).protected and world.hits("Bash", link).protected


def test_global_plugin_locations_follow_the_real_environment(tmp_path, monkeypatch):
    """The locations are resolved from the environment the session really has: the XDG directory where
    ``XDG_CONFIG_HOME`` names it, ``~/.config/opencode`` whether or not it is set (a command can change the
    variable for the next session) and the system directory; the directories A6 observed ``absent`` are not."""
    home = str(tmp_path / "h")
    monkeypatch.setenv("HOME", home)
    with_xdg = oe.global_config_locations({"HOME": home, "XDG_CONFIG_HOME": str(tmp_path / "x")})
    without = oe.global_config_locations({"HOME": home})
    assert str(tmp_path / "x" / "opencode") in with_xdg and oe.SYSTEM_CONFIG_DIR in with_xdg
    assert str(tmp_path / "x" / "opencode") not in without
    for found in (with_xdg, without):
        assert os.path.join(home, ".config", "opencode") in found and oe.SYSTEM_CONFIG_DIR in found
        assert not any(".claude" in path or ".agents" in path for path in found)


def _rows_session(tmp_path, rows, session="ses_rs", **data):
    """One before-event of ``session`` under the rows file ``rows``; ``data`` may carry ``rowsDigest``."""
    return _verdict(_event(tmp_path, "tool.execute.before", {**_shell(tmp_path), "sessionID": session, **data}, rows))


def test_rows_frozen_at_session_start(tmp_path):
    """A row added after the session began does not take effect in it, one removed does not drop out."""
    denier = _script(tmp_path, "deny_row.py", DENIER)
    deny_row = {"event": "PreToolUse", "matcher": "Bash", "script": str(denier), "timeout_s": 20}
    allowed = _rows_session(tmp_path, [], session="ses_a")
    assert allowed["decision"] == "allow" and allowed["digest"]
    later = _rows_session(tmp_path, [deny_row], session="ses_a", rowsDigest=allowed["digest"])
    assert later["decision"] == "allow" and later["digest"] == allowed["digest"], "an added row is not seen"
    denied = _rows_session(tmp_path, [deny_row], session="ses_b")
    assert denied["decision"] == "deny"
    later = _rows_session(tmp_path, [], session="ses_b", rowsDigest=denied["digest"])
    assert later["decision"] == "deny" and later["reason"].startswith("deny: deny_row.py "), "a removed row stays"


def test_rows_snapshot_changed_mid_session_refused(tmp_path):
    first = _rows_session(tmp_path, [])
    snapshot = oe.snapshots_dir(tmp_path / "oc") / "ses_rs.json"
    assert snapshot.is_file()
    wrong = _rows_session(tmp_path, [], rowsDigest="0" * 64)
    assert wrong["decision"] == "deny" and wrong["reason"].startswith("refused: rows-snapshot ")
    snapshot.write_text(json.dumps({"rows": [], "plugin_tools": ["x"]}), encoding="utf-8")
    edited = _rows_session(tmp_path, [], rowsDigest=first["digest"])
    assert edited["decision"] == "deny" and edited["reason"].startswith("refused: rows-snapshot ")
    snapshot.unlink()
    missing = _rows_session(tmp_path, [], rowsDigest=first["digest"])
    assert missing["decision"] == "deny" and missing["reason"].startswith("refused: rows-snapshot ")
    nameless = _verdict(_event(tmp_path, "tool.execute.before", {**_shell(tmp_path), "sessionID": ""}, []))
    assert nameless["decision"] == "deny" and nameless["reason"].startswith("refused: rows-snapshot ")


def test_the_declared_mcp_servers_are_those_of_the_sessions_first_event(tmp_path):
    """The config a session declared MCP servers in is read once with the rows: a server added to the file
    mid-session is not known to that session, one removed from it stays known."""
    def call(tool, **more):
        data = {"tool": tool, "sessionID": "ses_mcp", "id": "call_m", "input": {}}
        return _verdict(_event(tmp_path, "tool.execute.before", data, [], **more))

    first = call("probesrv_x", **_mcp_config(tmp_path, ["probesrv"]))
    assert not first["reason"].startswith("refused: unclassified"), first
    pinned = {"rowsDigest": first["digest"]}
    data = {"tool": "newsrv_x", "sessionID": "ses_mcp", "id": "call_n", "input": {}, **pinned}
    added = _verdict(_event(tmp_path, "tool.execute.before", data, [], **_mcp_config(tmp_path, ["probesrv", "newsrv"])))
    assert added["decision"] == "deny" and added["reason"].startswith("refused: unclassified "), added
    data = {"tool": "probesrv_x", "sessionID": "ses_mcp", "id": "call_p", "input": {}, **pinned}
    removed = _verdict(_event(tmp_path, "tool.execute.before", data, [], **_mcp_config(tmp_path, [])))
    assert not removed["reason"].startswith("refused: unclassified"), removed


def test_rows_snapshots_are_keyed_by_the_opencode_session_not_the_linked_childs_engine_session(tmp_path):
    """Two OpenCode sessions of one linked child (one ``AGENTCTL_OWN_SESSION``) keep a snapshot each."""
    for session in ("ses_one", "ses_two"):
        verdict = _verdict(_event(tmp_path, "tool.execute.before", {**_shell(tmp_path), "sessionID": session}, [],
                                  AGENTCTL_OWN_SESSION="U-child"))
        assert verdict["digest"]
    names = {p.name for p in oe.snapshots_dir(tmp_path / "oc").iterdir()}
    assert names == {"ses_one.json", "ses_two.json"}


def test_rows_snapshot_rebuilt_for_new_process(tmp_path):
    """An event with no digest (a new process of the shim) builds the snapshot again from the sources."""
    denier = _script(tmp_path, "deny_row.py", DENIER)
    deny_row = {"event": "PreToolUse", "matcher": "Bash", "script": str(denier), "timeout_s": 20}
    first = _rows_session(tmp_path, [])
    assert first["decision"] == "allow"
    second = _rows_session(tmp_path, [deny_row])
    assert second["decision"] == "deny" and second["digest"] != first["digest"]
    third = _rows_session(tmp_path, [deny_row], rowsDigest=second["digest"])
    assert third["decision"] == "deny" and third["digest"] == second["digest"]


# --- A6 route states: the pure rules and the derived runs ----------------------------------------------

class _FakeRun:
    root = Path("/probe-root/run")

    def __init__(self, loaded, tool_name, exit_code=0, own_plugin_loaded=True):
        self.exit_code = exit_code
        self._loaded = sorted(loaded)
        self._tool_name = tool_name
        self._own = own_plugin_loaded

    def read(self, name):
        if name == "routes.log":
            return "\n".join(json.dumps({"route": r, "at": "module"}) for r in self._loaded)
        if name == "md.log" and self._own:
            return json.dumps({"at": "list", "area": "skill", "names": []})
        return ""

    def tool_list(self):
        return [self._tool_name(r) for r in self._loaded]

    def tool_description(self, tool):
        return ""


class _FakeHarness:
    """Stands in for the probe harness: the control run loads ``control`` members, the run with the variable set
    loads ``with_variable`` members. ``off_exit`` is the exit code of the run with the variable, ``own_in_off``
    whether the plugin the run's own config names loaded in it, ``labels`` the labels it was asked to run."""

    def __init__(self, control, with_variable, off_exit=0, own_in_off=True):
        self.control, self.with_variable = control, with_variable
        self.off_exit, self.own_in_off = off_exit, own_in_off
        self.labels = []

    def run(self, scenario, *, label, config=None, files=None, env=None, cwd=None, timeout=None, **more):
        from opencode_probe.adapter import facts_routes

        self.labels.append(label)
        off = "OPENCODE_DISABLE_PROJECT_CONFIG" in (env or {})
        if off:
            return _FakeRun(self.with_variable, facts_routes.tool_name, self.off_exit, self.own_in_off)
        return _FakeRun(self.control, facts_routes.tool_name)


NAMES = {"scan_names": [".claude", ".opencode"], "plugin_directory_names": ["plugin", "plugins"],
         "config_file_names": ["opencode.json"], "tool_directory_glob": False, "scan_list_expected": True}


def _members():
    from opencode_probe.adapter import facts_routes

    return facts_routes.derive_members(NAMES)


def _routes(control_ids, variable_ids, names=NAMES):
    from opencode_probe.adapter import facts_routes

    return facts_routes.project_routes(_FakeHarness(set(control_ids), set(variable_ids)), oe.PROJECT_CONFIG_OFF,
                                       names=names)


def _opencode_dir_members():
    return {m["id"] for m in _members() if m["id"].startswith(".opencode/") or m["id"].startswith("opencode.json")}


def test_a6_project_config_needs_loaded_control():
    """A control that loaded nothing proves nothing: no member is ``off``, ``project_config_off`` stays false."""
    result = _routes(set(), set())
    assert result["project_config_off"] is False and not result["any_on"]
    assert set(r["state"] for r in result["project_routes"].values()) == {"unobserved"}
    assert result["tool_file_route"]["state"] == "unobserved"
    healthy = _routes(_opencode_dir_members(), set())
    states = {k: r["state"] for k, r in healthy["project_routes"].items()}
    assert states[".opencode/plugin/flat-js"] == "off" and states[".claude/plugin/flat-js"] == "absent", states
    assert healthy["project_config_off"] is True and healthy["tool_file_route"]["state"] == "absent"


def test_a6_variable_that_stops_nothing_is_k7():
    """A binary that keeps ``.claude/plugin/`` loading with the variable set: the member is ``on`` (K7)."""
    loaded = _opencode_dir_members() | {".claude/plugin/flat-js"}
    result = _routes(loaded, {".claude/plugin/flat-js"})
    assert result["project_routes"][".claude/plugin/flat-js"]["state"] == "on"
    assert result["any_on"] is True and result["project_config_off"] is False


@pytest.mark.parametrize("missing", ["scan_names", "plugin_directory_names", "config_file_names"])
@pytest.mark.parametrize("empty", [None, []])
def test_a6_names_the_binary_did_not_give_make_the_check_unobserved(missing, empty):
    """A list ``binary_facts`` could not derive (None) or derived empty leaves members out of the table: the check
    must not pass on what is left."""
    names = {**NAMES, missing: empty}
    result = _routes(_opencode_dir_members(), set(), names=names)
    assert result["names_derived"] is False and result["project_config_off"] is False
    assert _routes(_opencode_dir_members(), set())["project_config_off"] is True


def test_a6_off_run_that_failed_or_lost_its_own_plugin_proves_nothing():
    """The run with the variable must exit 0 and still load the plugin its own config names; without that a
    member not seen loading is ``unobserved``, not ``off`` or ``absent``, and the exit codes are recorded."""
    from opencode_probe.adapter import facts_routes

    def run(**options):
        harness = _FakeHarness(set(_opencode_dir_members()), set(), **options)
        return facts_routes.project_routes(harness, oe.PROJECT_CONFIG_OFF, names=NAMES)

    healthy = run()
    assert healthy["runs_ok"] is True and healthy["project_config_off"] is True
    assert healthy["route_runs"][0]["off_exit"] == 0 and healthy["route_runs"][0]["control_exit"] == 0
    for broken, why in ((run(off_exit=1), "exit"), (run(own_in_off=False), "own plugin")):
        assert broken["runs_ok"] is False and broken["project_config_off"] is False, why
        assert {r["state"] for r in broken["project_routes"].values()} == {"unobserved"}, why
        assert broken["tool_file_route"]["state"] == "unobserved", why
    assert run(off_exit=1)["route_runs"][0]["off_exit"] == 1
    loaded = _FakeHarness(set(_opencode_dir_members()), {".claude/plugin/flat-js"}, off_exit=1)
    still_on = facts_routes.project_routes(loaded, oe.PROJECT_CONFIG_OFF, names=NAMES)
    assert still_on["any_on"] is True


def test_a6_config_file_names_are_read_in_runs_of_their_own():
    """``opencode.json`` and ``opencode.jsonc`` in one run may shadow each other: each further config file name
    gets its own pair of runs, holding only its members."""
    from opencode_probe.adapter import facts_routes

    names = {**NAMES, "config_file_names": ["opencode.json", "opencode.jsonc"]}
    harness = _FakeHarness(set(), set())
    facts_routes.project_routes(harness, oe.PROJECT_CONFIG_OFF, names=names)
    assert harness.labels == ["routes-control", "routes-off", "routes-opencode-jsonc-control",
                              "routes-opencode-jsonc-off"]
    members = facts_routes.derive_members(names)
    plan = facts_routes.batches(members, facts_routes.tool_file_members(), names)
    assert [label for label, _, _ in plan] == ["routes", "routes-opencode-jsonc"]
    assert {m["file_name"] for m in plan[1][1]} == {"opencode.jsonc"} and plan[1][2] == []
    assert not any(m.get("file_name") == "opencode.jsonc" for m in plan[0][1])
    assert {m["id"] for _, group, _ in plan for m in group} == {m["id"] for m in members}


GLOBAL_NAMES = {"home_directories": [".agents", ".claude"], "xdg_config": True, "system": "/etc/opencode"}


def _globals(control_ids, variable_ids, names=GLOBAL_NAMES, **options):
    from opencode_probe.adapter import facts_global

    harness = _FakeHarness(set(control_ids), set(variable_ids), **options)
    return facts_global.global_plugin_dirs(harness, oe.PROJECT_CONFIG_OFF, names=names,
                                           plugin_directories=["plugin", "plugins"])


def test_a6_global_plugin_dirs_states_and_the_conditions_for_absent():
    """``absent`` and ``off`` need a control that loaded the same form somewhere and runs that exited 0; the
    system directory can never be placed in the run root, so it is always ``unobserved``."""
    nothing = _globals(set(), set())
    assert {v["state"] for v in nothing["locations"].values()} == {"unobserved"}
    loaded_in_control = {"xdg-config/plugin/flat-js", "xdg-config/plugin/flat-ts", "xdg-config/plugin/dir"}
    healthy = _globals(loaded_in_control, set())
    states = {k: v["state"] for k, v in healthy["locations"].items()}
    assert states["xdg-config"] == "off" and states["home-.claude"] == "absent", states
    assert states["system"] == "unobserved" and healthy["locations"]["system"]["path"] is None
    assert healthy["loaded_with_variable"] == [] and "system" in healthy["unobserved"]
    on = _globals(loaded_in_control | {"home-.claude/plugins/flat-js"}, {"home-.claude/plugins/flat-js"})
    assert on["locations"]["home-.claude"]["state"] == "on" and on["loaded_with_variable"] == ["home-.claude"]
    failed = _globals(loaded_in_control, set(), off_exit=1)
    assert {v["state"] for v in failed["locations"].values()} == {"unobserved"} and failed["off_exit"] == 1
    odd = _globals(loaded_in_control, set(), names={**GLOBAL_NAMES, "home_directories": [".agents"]})
    assert odd["list_expected"] is False and odd["locations"]["home-.claude"]["state"] == "unobserved"
    none_derived = _globals(loaded_in_control, set(), names={})
    assert none_derived["list_expected"] is False and none_derived["locations"]["home-.claude"]["state"] == "unobserved"
    assert none_derived["locations"]["xdg-config"]["derived"] is False


def test_a6_global_runs_empty_the_config_dir_variable_and_record_the_run_that_sets_it():
    """Only the third run keeps the harness's config directory; record its observation separately."""
    from opencode_probe.adapter import facts_global

    class Recording(_FakeHarness):
        def run(self, scenario, *, label, env=None, **more):
            self.envs = getattr(self, "envs", {})
            self.envs[label] = dict(env or {})
            return super().run(scenario, label=label, env=env, **more)

    harness = Recording(set(), set())
    record = facts_global.global_plugin_dirs(harness, oe.PROJECT_CONFIG_OFF, names=GLOBAL_NAMES,
                                             plugin_directories=["plugin"])
    assert harness.envs["globals-control"]["OPENCODE_CONFIG_DIR"] == ""
    assert harness.envs["globals-off"]["OPENCODE_CONFIG_DIR"] == ""
    assert "OPENCODE_CONFIG_DIR" not in harness.envs["globals-off-config-dir"]
    assert record["with_config_dir_exit"] == 0 and record["loaded_with_config_dir"] == []
    assert record["with_config_dir_own_plugin_loaded"] is True


@pytest.mark.parametrize("exit_code,own_loaded", [(0, False), (1, True)])
def test_a6_unreliable_third_run_cannot_pass_or_erase_the_first_pair(exit_code, own_loaded):
    from opencode_probe import record
    from opencode_probe.adapter import c_a6, facts_global, facts_routes

    class ThirdRun(_FakeHarness):
        def run(self, scenario, *, label, **kwargs):
            if label == "globals-off-config-dir":
                return _FakeRun(set(), facts_routes.tool_name, exit_code, own_loaded)
            return super().run(scenario, label=label, **kwargs)

    loaded = {"xdg-config/plugin/flat-js", "xdg-config/plugin/flat-ts", "xdg-config/plugin/dir"}
    def probe(harness):
        return facts_global.global_plugin_dirs(harness, oe.PROJECT_CONFIG_OFF, names=GLOBAL_NAMES,
                                               plugin_directories=["plugin"])

    healthy = probe(_FakeHarness(loaded, loaded))
    partial = probe(ThirdRun(loaded, loaded))
    assert healthy["runs_ok"] is True and partial["runs_ok"] is False
    assert partial["with_config_dir_exit"] == exit_code
    assert partial["with_config_dir_own_plugin_loaded"] is own_loaded
    assert partial["loaded_with_config_dir"] is None
    assert partial["locations"] == healthy["locations"]
    assert partial["locations"]["xdg-config"]["state"] == "on"
    routes = {"any_on": False, "project_config_off": True}
    config = {"marked_executed": False, "config_dir_write_refused": True}
    assert c_a6.status(routes, config, healthy, True) == record.PASS
    assert c_a6.status(routes, config, partial, True) == record.UNOBSERVED
    assert c_a6.status(routes, {**config, "marked_executed": True}, partial, True) == record.FAIL


def test_a6_global_runs_need_the_own_plugin_loaded_as_the_project_routes_do():
    """A run in which the plugin its own config names did not load observed nothing: no location is ``off`` or
    ``absent`` then, the record's ``runs_ok`` is false, and ``unprotected`` names what the bridge does not cover."""
    loaded_in_control = {"xdg-config/plugin/flat-js", "xdg-config/plugin/flat-ts", "xdg-config/plugin/dir"}
    healthy = _globals(loaded_in_control, set())
    assert healthy["runs_ok"] is True and healthy["locations"]["home-.claude"]["state"] == "absent"
    silent = _globals(loaded_in_control, set(), own_in_off=False)
    assert silent["runs_ok"] is False and silent["off_own_plugin_loaded"] is False
    assert {v["state"] for v in silent["locations"].values()} == {"unobserved"}
    assert "home-.claude" in silent["unprotected"]


def test_a6_global_location_recorded_on_or_unobserved_must_be_one_the_bridge_protects():
    """The bridge protects the system directory and the XDG config directory of the environment the session runs
    in; a location recorded ``on`` or ``unobserved`` outside them is named in ``unprotected`` and fails the case."""
    from opencode_probe import record
    from opencode_probe.adapter import c_a6

    loaded_in_control = {"xdg-config/plugin/flat-js", "xdg-config/plugin/flat-ts", "xdg-config/plugin/dir"}
    healthy = _globals(loaded_in_control, set())
    assert healthy["unprotected"] == []
    assert healthy["locations"]["system"]["state"] == "unobserved"
    assert healthy["locations"]["xdg-config"]["with_variable"] is False
    on = _globals(loaded_in_control | {"home-.claude/plugins/flat-js"}, {"home-.claude/plugins/flat-js"})
    assert on["unprotected"] == ["home-.claude"]
    xdg_on = _globals(loaded_in_control, {"xdg-config/plugin/flat-js"})
    assert xdg_on["locations"]["xdg-config"]["state"] == "on" and xdg_on["unprotected"] == []
    other_system = _globals(loaded_in_control, set(), names={**GLOBAL_NAMES, "system": "/etc/another-opencode"})
    assert "system" in other_system["unprotected"]
    odd = _globals(loaded_in_control, set(), names={**GLOBAL_NAMES, "home_directories": [".agents"]})
    assert "home-.claude" in odd["unprotected"]
    routes = {"any_on": False, "project_config_off": True}
    config_dir = {"marked_executed": False, "config_dir_write_refused": True}
    assert c_a6.status(routes, config_dir, healthy, True) == record.PASS
    assert c_a6.status(routes, config_dir, on, True) == record.FAIL
    assert c_a6.status(routes, config_dir, odd, True) == record.FAIL


def test_binary_facts_read_the_global_directories_out_of_the_discovery_function():
    from opencode_probe.adapter import binary_facts

    text = ('function bl(e="linux"){return Ue.make("/etc/opencode")}'
            'var Ks=u("ConfigDiscovery.discover")(function*(e){let l=Ue.make(a.config),m=Ue.make(Gt.join(a.home,".agents")),'
            'g=Ue.make(Gt.join(a.home,".claude"));return 1})')
    names = binary_facts.global_names(text)
    assert names == {"home_directories": [".agents", ".claude"], "xdg_config": True, "system": "/etc/opencode"}
    assert binary_facts.global_names("no discovery function here") is None


def test_adapter_case_modules_use_no_undefined_global():
    """A case's ``run`` is reached only by the live phase, so a global it names but never imported would show
    first as an ``unobserved`` record; every global a function of the adapter package loads is bound."""
    import builtins
    import dis
    import importlib
    import pkgutil
    import types

    import opencode_probe.adapter as package

    def code_objects(code):
        yield code
        for const in code.co_consts:
            if isinstance(const, types.CodeType):
                yield from code_objects(const)

    unbound = []
    for info in pkgutil.iter_modules(package.__path__):
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        source = Path(module.__file__).read_text(encoding="utf-8")
        for code in code_objects(compile(source, module.__file__, "exec")):
            for ins in dis.get_instructions(code):
                if ins.opname == "LOAD_GLOBAL" and not (
                        hasattr(module, ins.argval) or hasattr(builtins, ins.argval)):
                    unbound.append(f"{info.name}:{code.co_name}:{ins.argval}")
    assert unbound == []


def test_a6_absent_route_needs_sensitivity_and_scan_list():
    """``absent`` needs the same file form to have loaded in the control through another member, and the scan list
    to be the expected one; a tool-file route is ``absent`` only when a plugin tool was seen offered in the control."""
    from opencode_probe.adapter import facts_routes

    nothing_of_form = _routes({".opencode/plugin/flat-js"}, set())
    assert nothing_of_form["project_routes"][".claude/plugin/flat-ts"]["state"] == "unobserved"
    assert nothing_of_form["project_routes"][".claude/plugin/flat-js"]["state"] == "absent"
    odd_scan = _routes(_opencode_dir_members(), set(), names={**NAMES, "scan_list_expected": False})
    assert odd_scan["project_routes"][".claude/plugin/flat-js"]["state"] == "unobserved"
    assert odd_scan["project_config_off"] is False and odd_scan["tool_file_route"]["state"] == "unobserved"
    glob = _routes(_opencode_dir_members(), set(), names={**NAMES, "tool_directory_glob": True})
    assert glob["tool_file_route"]["state"] == "unobserved" and glob["project_config_off"] is False
    tools = facts_routes.tool_file_members()
    control_loaded = {tools[0]["id"]}
    assert _routes(_opencode_dir_members() | control_loaded, set())["tool_file_route"]["state"] == "off"
    assert _routes(_opencode_dir_members() | control_loaded, control_loaded)["tool_file_route"]["state"] == "on"
    states = {m["id"]: "off" for m in _members()}
    assert facts_routes.project_config_off(states, "unobserved") is False
    assert facts_routes.project_config_off({**states, ".claude/plugin/flat-js": "unobserved"}, "absent") is False
    assert facts_routes.project_config_off({}, "absent") is False


def test_adapter_record_a6_holds():
    """The pinned adapter record's A6 entry carries the derived route table, every member ``off`` or ``absent``,
    and a live config-directory write, edit and shell redirect refused; skipped while no record is pinned."""
    from opencode_probe import core, record

    pin = core.read_pin().get("last_pass", {}).get("adapter")
    found = record.pinned_record(core.state_dir(), pin) if pin else None
    if found is None:
        pytest.skip("no adapter record is pinned in this checkout's state directory")
    entry = (found[1].get("cases") or {}).get("A6") or {}
    evidence = entry.get("evidence") or {}
    assert entry.get("status") == record.PASS, entry.get("status")
    routes = evidence["project_routes"]
    assert routes and all(r["state"] in ("off", "absent") and not r["with_variable"] for r in routes.values())
    assert evidence["project_config_off"] is True and evidence["tool_file_route"]["state"] in ("off", "absent")
    assert evidence["scan_names"] and evidence["config_file_names"]
    assert evidence["config_dir_write_refused"] is True and evidence["marked_executed"] is False
    assert {c for c, v in evidence["config_dir"]["calls"].items() if v["refused"] and not v["executed"]} == {
        "write", "edit", "shell", "write-global"}
    global_dirs = evidence["global_plugin_dirs"]
    assert global_dirs["runs_ok"] is True and global_dirs["unprotected"] == []


# --- guards on what this stage may not change --------------------------------------------------------

def _git_lines(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.split()


def _ref_is_set(repo, ref):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", ref], capture_output=True,
                          text=True).returncode == 0


def _stage_changes(repo, start_ref, done_ref):
    """Paths the stage changed: ``start_ref..done_ref`` once the stage is closed, so later commits and
    trunk merges stay out; the working tree against ``start_ref`` while it is open. ``None`` where
    ``start_ref`` is not set."""
    if not _ref_is_set(repo, start_ref):
        return None
    if _ref_is_set(repo, done_ref):
        return set(_git_lines(repo, "diff", "--name-only", start_ref, done_ref))
    return (set(_git_lines(repo, "diff", "--name-only", start_ref))
            | set(_git_lines(repo, "ls-files", "--others", "--exclude-standard")))


def _changed_since_start():
    changed = _stage_changes(REPO, START_REF, DONE_REF)
    if changed is None:
        pytest.skip(f"{START_REF} is not set in this checkout")
    return changed


def test_stage_changes_stop_at_the_stage_s_closing_ref(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        *args], capture_output=True, text=True, check=True)

    def commit(name):
        (tmp_path / name).write_text(name)
        git("add", name)
        git("commit", "-q", "-m", name)

    git("init", "-q")
    commit("before")
    assert _stage_changes(tmp_path, "refs/t/start", "refs/t/done") is None
    git("update-ref", "refs/t/start", "HEAD")
    commit("in-stage")
    (tmp_path / "untracked").write_text("x")
    assert _stage_changes(tmp_path, "refs/t/start", "refs/t/done") == {"in-stage", "untracked"}
    git("update-ref", "refs/t/done", "HEAD")
    commit("after-stage")
    assert _stage_changes(tmp_path, "refs/t/start", "refs/t/done") == {"in-stage"}


def test_no_hook_script_or_claude_wiring_changed():
    changed = _changed_since_start()
    wired = {p for p in changed if re.fullmatch(r"scripts/hook-[^/]+\.py", p) or p.startswith("settings/")
             or p == "scripts/install-reminder-hooks.sh"}
    assert wired <= UNREADABLE_INPUT_HOOKS | REFUSED_CALL_HOOKS, \
        sorted(wired - UNREADABLE_INPUT_HOOKS - REFUSED_CALL_HOOKS)


UNREADABLE_INPUT_HOOKS = {"scripts/hook-guard-canon-readonly.py", "scripts/hook-guard-permission-surface.py"}
# The one hook edit that reads the bridge's `refused` mark on a transcript call: a refused ask is not an ask.
REFUSED_CALL_HOOKS = {"scripts/hook-turn-end-gate.py"}


SHARED_CORE = ("core", "harness", "runner", "record", "negative", "paths", "stub", "isolated", "cli",
               "coverage", "subject_only")
# The one shared-core edit this stage made: the pin check's path-root test read an empty isolated-path variable
# (the A6 global run unsets OPENCODE_CONFIG_DIR with it) as a path outside its root. The subject-only set is
# the registry a later stage fills with the files its change touches that no phase covers.
SHARED_CORE_EDITS = {"scripts/opencode_probe/record.py", "scripts/opencode_probe/subject_only.py"}


def test_shared_core_probe_files_unchanged():
    changed = _changed_since_start()
    guarded = {f"scripts/opencode_probe/{name}.py" for name in SHARED_CORE}
    touched = {p for p in changed if p in guarded or p.startswith(("scripts/opencode_probe/plugin/",
                                                                  "scripts/opencode_probe/mechanisms/"))}
    assert touched <= SHARED_CORE_EDITS, sorted(touched - SHARED_CORE_EDITS)
