// @ts-nocheck
// OpenCode plugin shim of the agent's gates. It forwards OpenCode hook events to
// scripts/opencode-gate-bridge.py, which runs Core's unchanged hook scripts, and carries out the
// verdict: a throw in tool.execute.before refuses the call, a deny of the idle hook continues the turn.
// The shim holds no gate logic of its own beyond what no hook script can do on OpenCode: the grep
// credential gate (a permission deny never matches grep), the session-id prefix of every shell
// command, the idle loop cap, and the refusal of the tools that move a session or a worktree.
// Written without type annotations so a plain JavaScript runtime can load the same text.
//
// OpenCode skips, without a word, a plugin whose setup throws, which would leave every tool call ungated.
// So setup never throws: a failure it cannot survive leaves hooks that refuse the tool calls, and the
// outcome is written to the setup marker for the launcher to check. The marker is only ever overwritten,
// so a launcher must delete the one of an earlier launch before it starts OpenCode, or a plugin that was
// skipped would be read as the earlier launch's "ok".
//
// A relative path of a tool call is resolved by OpenCode against the directory of its session. The shim
// asks ctx.session.get for that directory per session and hands it to the bridge, which resolves every path
// the way OpenCode does (probe A6, path_forms) before a hook sees it. When the directory of a session cannot
// be had, every tool call of it is refused: the setup directory is not guessed in its place, since under
// ``opencode serve`` one process holds sessions of several directories.
//
// Environment: AGENT_GATE_BRIDGE (bridge script path), AGENT_GATE_PYTHON (interpreter, default the `python3`
// of PATH; resolved once at load to its real path, and run with -I),
// AGENT_GATE_LOG (a file that gets one JSON line per refusal and decision, never a tool result),
// AGENT_GATE_SETUP_MARKER (a file that gets {"status": "ok" | "failed", "failures": [...]} once setup ran).
import { spawn, spawnSync } from "node:child_process";
import { accessSync, appendFileSync, constants as fsConstants, realpathSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, delimiter, dirname, isAbsolute, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const BRIDGE = process.env.AGENT_GATE_BRIDGE || resolve(HERE, "..", "..", "..", "scripts", "opencode-gate-bridge.py");
// The interpreter is resolved once, here, to the real path of an executable file: the configured value of the
// launch environment, else the first `python3` on its PATH. A later change of PATH (or a new `python3` earlier on
// it) cannot select another one. A failed lookup stays failed for the lifetime of the plugin; neither setup
// nor an event may start a process in that case.
function resolveInterpreter(name, searchPath) {
  const candidates = name.includes(sep) ? [name] : searchPath.split(delimiter).filter(Boolean).map((dir) => resolve(dir, name));
  for (const candidate of candidates) {
    try {
      accessSync(candidate, fsConstants.X_OK);
      const real = realpathSync(candidate);
      if (statSync(real).isFile()) return real;
    } catch (error) {
      // try the next PATH entry
    }
  }
  return null;
}
const PYTHON = resolveInterpreter(process.env.AGENT_GATE_PYTHON || "python3", process.env.PATH || "");
const NO_INTERPRETER = "gate bridge interpreter unavailable at plugin load";
// -I: no PYTHON* variables, no user site, and the bridge's directory is not put first on sys.path (the bridge adds it last).
const PYTHON_FLAGS = ["-I"];
const LOG = process.env.AGENT_GATE_LOG || "/dev/null";
const MARKER = process.env.AGENT_GATE_SETUP_MARKER || "";
const DENIED_TOOLS = new Set(["opencode_worktree_create", "opencode_worktree_remove", "opencode_session_move"]);
// Mirrors scripts/lib/opencode_events.py's EDITOR_TOOLS: the raw ids this shim offers as tools, and the
// Claude tool name the bridge judges each one as (classify_tool, ARGUMENT_CLASSES). Property names are
// OpenCode's own camelCase, not Claude's, so claude_input's strict mapping (and so resolve_path) applies.
const EDITOR_SCHEMAS = {
  agent_edit: {
    description: "Replace an exact, uniquely-matching occurrence of a string in an existing file (every occurrence, with replaceAll). Judged exactly as the built-in edit tool.",
    properties: { path: { type: "string" }, oldString: { type: "string" }, newString: { type: "string" }, replaceAll: { type: "boolean" } },
    required: ["path", "oldString", "newString"],
  },
  agent_write: {
    description: "Write content to a file, creating it if needed and overwriting it if it already exists. Judged exactly as the built-in write tool.",
    properties: { path: { type: "string" }, content: { type: "string" } },
    required: ["path", "content"],
  },
};
const WITHHELD = "[search output withheld: it could not be checked against the credential paths]";
const TEXT_EVENT = "session.text.ended"; // the bridge's name for the text an assistant message ended with (opencode_events.TEXT_EVENT)
const REFUSED_EVENT = "tool.refused"; // the bridge's name for a call refused outside it (opencode_events.REFUSED_EVENT)
const NO_MATCH = "No matches found"; // OpenCode 2.3.2's whole answer to a grep with no hit (probe A6, search_and_output)

function log(entry) {
  try {
    appendFileSync(LOG, JSON.stringify(entry) + "\n");
  } catch (error) {
    // an unwritable log must not unload the gates
  }
}

function writeMarker(failures) {
  if (!MARKER) return;
  try {
    writeFileSync(MARKER, JSON.stringify({ status: failures.length ? "failed" : "ok", failures }) + "\n");
  } catch (error) {
    log({ at: "marker-error", error: String(error) });
  }
}

function refuse(message) {
  throw new Error(message); // gate:refuse
}

function quote(text) {
  return "'" + String(text).replace(/'/g, "'\\''") + "'";
}

// A refusal the shim makes itself reads "refused: <class> <detail>" (the bridge's own refusals read the same);
// a hook's deny, which the bridge hands over, reads "deny: <script> <reason>". The class names are the bridge's
// (REFUSAL_CLASSES in scripts/lib/opencode_events.py).
const refused = (cls, detail) => `refused: ${cls} ${detail}`;

// OpenCode loads code from a project's own config unless OPENCODE_DISABLE_PROJECT_CONFIG=1 is set for the
// process, and OPENCODE_CONFIG_PROJECT_DISABLE, when set, wins over it (probe A6): a session started without the
// variable may be running code the gates were never written against.
const PROJECT_CONFIG_OFF = process.env.OPENCODE_DISABLE_PROJECT_CONFIG === "1" && process.env.OPENCODE_CONFIG_PROJECT_DISABLE === undefined;

// The digest of each session's rows snapshot, as the bridge answered it at the session's first event.
const digests = new Map();

// A bridge that does not answer in time is a failed bridge: the call is refused, not left waiting.
const BRIDGE_TIMEOUT_MS = Number(process.env.AGENT_GATE_BRIDGE_TIMEOUT_MS) > 0 ? Number(process.env.AGENT_GATE_BRIDGE_TIMEOUT_MS) : 300000;

function runBridge(args, input) {
  if (PYTHON === null) return Promise.resolve({ code: -1, out: "", err: NO_INTERPRETER });
  return new Promise((done) => {
    const child = spawn(PYTHON, [...PYTHON_FLAGS, BRIDGE, ...args], { stdio: ["pipe", "pipe", "pipe"] });
    let out = "";
    let err = "";
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      done({ code: -2, out, err: `timed out after ${BRIDGE_TIMEOUT_MS} ms` });
    }, BRIDGE_TIMEOUT_MS);
    child.stdout.on("data", (chunk) => (out += chunk));
    child.stderr.on("data", (chunk) => (err += chunk));
    child.on("error", (error) => (clearTimeout(timer), done({ code: -1, out, err: String(error) })));
    child.on("close", (code) => (clearTimeout(timer), done({ code, out, err })));
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(input));
  });
}

async function verdict(name, input, cwd) {
  const session = input && input.sessionID;
  const sent = { ...input, cwd };
  if (session && digests.has(session)) sent.rowsDigest = digests.get(session);
  const result = await runBridge(["event", name], sent);
  if (result.code !== 0) return { failed: `gate bridge failed (${name}, exit ${result.code}): ${result.err.trim().slice(0, 300)}` };
  try {
    const answer = JSON.parse(result.out);
    if (session && answer && typeof answer.digest === "string" && !digests.has(session)) digests.set(session, answer.digest);
    return answer;
  } catch (error) {
    return { failed: `gate bridge answered no JSON (${name})` };
  }
}

function bridgeValue(command) {
  if (PYTHON === null) throw new Error(NO_INTERPRETER);
  const result = spawnSync(PYTHON, [...PYTHON_FLAGS, BRIDGE, command], { encoding: "utf8" });
  if (result.status !== 0) throw new Error(`gate bridge ${command} failed: ${String(result.error || result.stderr).slice(0, 200)}`);
  return JSON.parse(result.stdout);
}

// The path with its symlinks resolved; the tail that does not exist yet is kept as written, under the
// real path of its nearest existing ancestor.
function realPath(path) {
  const tail = [];
  let head = resolve(path);
  for (;;) {
    try {
      return resolve(realpathSync(head), ...tail);
    } catch (error) {
      const parent = dirname(head);
      if (parent === head) return resolve(path);
      tail.unshift(basename(head));
      head = parent;
    }
  }
}

// The absolute path OpenCode 2.3.2 takes a path argument to name, for exactly the forms probe A6 recorded
// (the bridge's resolve_path is the same rule): empty or not given is the session directory; "~" and "~/..."
// are the home directory; a leading "/" is absolute; any other form (~user, $HOME, file://..., .., ./) is
// relative to the session directory. null for anything else (a value that is no string, a NUL byte) and when
// a directory it needs is unknown: a form that was not recorded is refused, not guessed.
function resolveForm(given, cwd) {
  if (given === undefined || given === null) given = "";
  if (typeof given !== "string" || given.includes("\0")) return null;
  if (given === "~" || given.startsWith("~/")) {
    const home = homedir();
    const rest = given.slice(2);
    return home && isAbsolute(home) && !rest.startsWith("/") ? resolve(home, rest) : null;
  }
  if (given.startsWith("/")) return resolve(given);
  return cwd && isAbsolute(cwd) ? resolve(cwd, given) : null;
}

// The absolute path a grep searches.
const searchRoot = (cwd, input) => resolveForm(input.input?.path, cwd);

const within = (path, root) => path === root || path.startsWith(root + sep);

// A path is judged by its lexical form and by its real path, against the lexical and the real form of
// every credential path, so a symlink on either side cannot move one out of the other's reach.
// The credential paths are resolved again at each call, so a link made after setup is still seen.
function pathGate(credentials) {
  const forms = (path) => [resolve(path), realPath(path)];
  return () => {
    const roots = credentials.flatMap(forms);
    return {
      refused: (path) => forms(path).some((p) => roots.some((c) => within(p, c))),
      risky: (path) => forms(path).some((p) => roots.some((c) => within(c, p))),
    };
  };
}

// "Found N matches", then per file a line "<abs path>:" and indented "Line N: ..." lines, possibly an
// unindented note. A file's block runs to the next path line; a note never ends a refused block.
// A shape that is not this one cannot be checked, so when the search root holds a credential path the
// text is withheld instead of passed.
function filterText(text, refused, risky) {
  if (text === NO_MATCH) return { text, removed: 0 }; // what a search with no hit answers: nothing to hide
  const unchecked = risky ? { text: WITHHELD, removed: 1 } : { text, removed: 0 };
  const lines = text.split("\n");
  if (!/^Found \d+ matches$/.test(lines[0])) return unchecked;
  const kept = [];
  let keeping = true;
  let removed = 0;
  for (const line of lines.slice(1)) {
    if (line.length && !/^\s/.test(line) && line.endsWith(":")) {
      if (!isAbsolute(line)) return unchecked;
      keeping = !refused(line.slice(0, -1));
      if (!keeping) removed += 1;
    }
    if (keeping) kept.push(line);
  }
  if (removed === 0) return { text, removed };
  const matches = kept.filter((line) => /^ {2}Line \d+: /.test(line)).length;
  return { text: `Found ${matches} matches\n${kept.join("\n")}`, removed };
}

function scrub(value, filter, depth = 0) {
  if (typeof value === "string") return filter(value);
  if (depth > 8 || !value || typeof value !== "object") return value;
  for (const key of Object.keys(value)) value[key] = scrub(value[key], filter, depth + 1);
  return value;
}

// Every field of the grep result is filtered or, for a search root that holds a credential path, dropped,
// whatever its type: the model reads content[].text, but the whole result goes on to the bridge, the
// transcript and the logs. A text field is filtered; any other value is scrubbed string by string, or, under
// a risky root, emptied, since no text filter can vouch for it. Only a part's "type" is kept as it is.
function sanitizeGrepResult(input, refused, risky) {
  let removed = 0;
  const filter = (text) => {
    const filtered = filterText(text, refused, risky);
    removed = Math.max(removed, filtered.removed); // the fields repeat one result
    return filtered.text;
  };
  const emptied = (value) => (typeof value === "string" ? "" : Array.isArray(value) ? [] : value && typeof value === "object" ? {} : value);
  const field = (value) => (typeof value === "string" ? filter(value) : risky ? emptied(value) : scrub(value, filter));
  const result = input.result;
  if (typeof result === "string") {
    input.result = filter(result);
    return removed;
  }
  if (!result || typeof result !== "object") return removed;
  for (const key of Object.keys(result)) {
    if (key !== "content" || !Array.isArray(result.content)) {
      result[key] = field(result[key]);
      continue;
    }
    result.content = result.content.map((part) => {
      if (!part || typeof part !== "object") return field(part);
      for (const name of Object.keys(part)) {
        if (name !== "type" || typeof part.type !== "string") part[name] = field(part[name]);
      }
      return part;
    });
  }
  return removed;
}

// Offers every EDITOR_SCHEMAS id as a tool, each judged by the same before/after hooks as a built-in call
// (execute.before classifies it by EDITOR_TOOLS and asks the bridge, same as "edit"/"write"); execute() only
// runs once that verdict already allowed the call, and performs the write by asking the bridge's own
// editor-write subcommand to re-derive and re-check the call rather than trust this process's own judgment
// of it (E4: no cross-call state). No withholding predicate: A8's probe-only run showed every id already
// offered builtin edit/write alongside gpt's patch-only families with no run breaking (see the stage report);
// one is added here only if a later live run shows offering breaks a family.
function registerEditorTools(ctx, directory) {
  ctx.tool.transform((tools) => {
    for (const [name, schema] of Object.entries(EDITOR_SCHEMAS)) {
      tools.add({
        name,
        options: { codemode: false },
        description: schema.description,
        input: { type: "object", properties: schema.properties, required: schema.required },
        output: { type: "string" },
        execute: async (args, execCtx) => {
          const cwd = await directory({ sessionID: execCtx && execCtx.sessionID });
          if (!cwd) refuse(refused("directory", `${name} refused: the directory its session runs in is unknown`));
          const result = await runBridge(["editor-write"], { tool: name, input: args, cwd });
          if (result.code !== 0) refuse(refused("gate-setup", (result.err || `${name} failed`).trim().slice(0, 300)));
          try {
            const parsed = JSON.parse(result.out);
            return { output: `wrote ${parsed.filePath}` };
          } catch (error) {
            refuse(refused("gate-setup", `${name} answered no JSON`));
          }
        },
      });
    }
  });
}

function install(ctx, failures) {
  const located = ctx.location && typeof ctx.location.directory === "string" && isAbsolute(ctx.location.directory) ? ctx.location.directory : "";
  if (!located) failures.push("ctx.location.directory is absent at setup");
  if (!PROJECT_CONFIG_OFF) failures.push("OPENCODE_DISABLE_PROJECT_CONFIG=1 is not set for this process");
  // The directory of a session, which is where OpenCode resolves a relative path and runs a command (probe
  // A6): what ctx.session.get answers for it (a hook input names none). Only a successful answer is kept.
  // When the answer cannot be had the directory is "" and the call is refused: neither this process's
  // working directory nor the directory OpenCode was started in is the session's, under ``opencode serve``.
  // An input that names no session (none of the tool hooks) gets the setup directory.
  const sessions = new Map();
  const directory = async (input) => {
    const id = input && input.sessionID;
    if (!id) return located;
    if (sessions.has(id)) return sessions.get(id);
    try {
      if (typeof ctx.session.get !== "function") throw new Error("ctx.session.get is not available");
      let timer;
      const answer = await Promise.race([
        ctx.session.get({ sessionID: id }),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`ctx.session.get timed out after ${BRIDGE_TIMEOUT_MS} ms`)), BRIDGE_TIMEOUT_MS); }),
      ]).finally(() => clearTimeout(timer));
      const found = answer?.location?.directory;
      if (typeof found !== "string" || !isAbsolute(found)) throw new Error("ctx.session.get gave no absolute directory");
      sessions.set(id, found);
      return found;
    } catch (error) {
      log({ at: "session-directory-error", sessionID: id, error: String(error).slice(0, 200) });
      return "";
    }
  };
  let credentials = [];
  let idleMax = 0;
  let unavailable = "";
  try {
    credentials = bridgeValue("credential-paths");
    idleMax = bridgeValue("idle-cap");
  } catch (error) {
    unavailable = String(error.message || error);
    failures.push(`bridge: ${unavailable}`);
  }
  const gate = pathGate(credentials);
  const idle = new Map();
  const greps = new Map();
  // What OpenCode announces about a session (the text an assistant message ended with, the session's creation
  // and deletion) and the calls the shim refused are forwarded to the bridge one after another in the order
  // they arrived. Each session keeps the tail of that chain; a hook that asks the bridge for a decision awaits
  // it first, so everything announced before the decision is in the transcript the decision's rows read. A
  // link joins the chain in the tick its event arrives, before any await: nothing else in flight (another
  // event's forward, a directory lookup) can order a later hook's decision ahead of it. A chain never rejects.
  const forwards = new Map();
  const pendingForwards = (sessionID) => forwards.get(sessionID) || Promise.resolve();
  const chained = (sessionID, work) => {
    if (typeof sessionID !== "string" || !sessionID) return Promise.resolve(work()).catch((error) => log({ at: "forward-error", error: String(error).slice(0, 200) }));
    const link = pendingForwards(sessionID)
      .then(work)
      .catch((error) => log({ at: "forward-error", sessionID, error: String(error).slice(0, 200) }));
    forwards.set(sessionID, link);
    link.then(() => {
      if (forwards.get(sessionID) === link) forwards.delete(sessionID);
    });
    return link;
  };
  const asked = async (name, input, cwd) => {
    await pendingForwards(input && input.sessionID);
    return verdict(name, input, cwd);
  };
  // A call refused here, or whose verdict failed, never reached the bridge's own record of the call: the bridge
  // is told, so the transcript holds the call (without its input) and a text before it is not read as the text
  // a turn ended with. The refusal does not wait for it.
  const turnDown = (input, message) => {
    const data = { sessionID: input && input.sessionID, id: input && input.id, tool: input && input.tool };
    chained(data.sessionID, async () => {
      const answer = await verdict(REFUSED_EVENT, data, "");
      if (answer.failed) log({ at: "bridge-error", event: REFUSED_EVENT, error: answer.failed });
    });
    refuse(message);
  };
  let shellBound = true;
  log({ at: "loaded", credential_paths: credentials.length });

  ctx.tool.hook("execute.before", async (input) => {
    const tool = input.tool;
    if (unavailable) {
      log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "setup failed" });
      turnDown(input, refused("gate-setup", `the agent gates did not set up (${unavailable}); ${tool} refused`));
      return;
    }
    if (!PROJECT_CONFIG_OFF) {
      log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "project config not off" });
      turnDown(input, refused("project-config", "OPENCODE_DISABLE_PROJECT_CONFIG=1 is not set (or OPENCODE_CONFIG_PROJECT_DISABLE is), so the session may have loaded code from the project's own OpenCode config"));
      return;
    }
    if (DENIED_TOOLS.has(tool)) {
      log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "denied by name" });
      turnDown(input, refused("refused-tool", `${tool} is denied by the agent gates`));
      return;
    }
    if (tool === "shell" && !shellBound) {
      log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "shell hook not registered" });
      turnDown(input, refused("gate-setup", "shell is refused: the shell hook that binds a shell to the OpenCode session did not register"));
      return;
    }
    const cwd = await directory(input);
    if (!cwd) {
      log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "session directory unknown" });
      turnDown(input, refused("directory", `${tool} refused: the directory its session runs in is unknown, so no path or command can be placed`));
      return;
    }
    if (tool === "grep") {
      const path = searchRoot(cwd, input);
      if (path === null) {
        log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "search path not resolvable" });
        turnDown(input, refused("path-form", "grep refused: its search path is in a form OpenCode's resolver was not recorded to handle"));
        return;
      }
      if (gate().refused(path)) {
        log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, reason: "credential path" });
        turnDown(input, `deny: agent-gates credential path: ${path}`);
        return;
      }
      greps.set(input.id, path);
    }
    const answer = await asked("tool.execute.before", input, cwd);
    if (answer.failed || answer.decision !== "allow") {
      const reason = answer.failed ? refused("gate-setup", answer.failed) : answer.reason || refused("gate-setup", "the gate bridge answered no decision");
      // The full reason is recorded verbatim: a denial naming a child's own config path (E6's write-scope
      // refusal) must stay whole for a reader to match it against that exact path, not a 200-char prefix of it.
      log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool, script: answer.script || "bridge", detail: String(reason), rows: answer.rows || [] });
      greps.delete(input.id);
      turnDown(input, reason);
      return;
    }
    // The only "allow" this hook can ever attest to is its own before-hook verdict: the bridge's editor-write
    // re-check (registerEditorTools's own execute(), a second, independent gate) can still refuse the write
    // afterwards, so this entry pairs with an unchanged target as often as a changed one. Logged for every tool,
    // not only the editor ids: a plugin-registered editor-shaped tool is gated here too, and without this entry
    // its allowed write cannot be told apart from a write that never met the gate.
    log({ at: "allow", mechanism: "PreToolUse", id: input.id, tool, rows: answer.rows || [] });
    if (tool === "shell" && typeof input.input?.command === "string") {
      input.input.command = `export AGENTCTL_HARNESS_SESSION_ID=${quote(input.sessionID)}; ${input.input.command}`;
    }
  });

  ctx.tool.hook("execute.after", async (input) => {
    const cwd = await directory(input);
    if (input.tool === "grep") {
      const path = greps.get(input.id) ?? searchRoot(cwd, input);
      greps.delete(input.id);
      let removed = 0;
      try {
        const paths = gate();
        removed = sanitizeGrepResult(input, paths.refused, path === null || paths.risky(path));
      } catch (error) {
        input.result = { content: [{ type: "text", text: WITHHELD }] };
        log({ at: "grep-filter-error", id: input.id, error: String(error) });
      }
      log({ at: "grep-filter", id: input.id, removed_blocks: removed });
    }
    const answer = await verdict("tool.execute.after", input, cwd);
    if (answer.failed) log({ at: "bridge-error", event: "tool.execute.after", error: answer.failed });
  });

  ctx.session.hook("prompt", async (input) => {
    const answer = await asked("session.prompt", input, await directory(input));
    if (answer.failed || answer.decision === "deny") {
      log({ at: "refusal", mechanism: "UserPromptSubmit", sessionID: input.sessionID });
      refuse(answer.failed || answer.reason || "prompt refused by a gate");
      return;
    }
    for (const line of answer.context || []) log({ at: "context", sessionID: input.sessionID, text: line });
  });

  // The turn's last text is in the session before the subscription delivers its own session.text.ended for it
  // (10/10 live runs under opencode serve): a context read started at idle-hook entry already holds the
  // stop-finished step's text, 11-31 ms before that event arrives. So the idle hook refreshes its view of the
  // session from ctx.session.context before it asks for a verdict, forwarding each assistant text part not yet
  // accepted by the bridge through the same chained forward the subscription itself uses (forwardText, defined
  // below). Every forward starts a bridge process, so texts already accepted are skipped rather than resent on
  // every turn end; a text still in flight may reach the bridge twice, and its de-duplication by message id and
  // part ordinal records it once. A failed or timed-out read changes nothing: it is logged and the
  // subscription's own forward, whenever it arrives, is all that runs.
  const acceptedTexts = new Map();
  const textKey = (data) => `${data.assistantMessageID}#${data.ordinal}`;
  const readSourceTexts = async (sessionID) => {
    let timer;
    try {
      const messages = await Promise.race([
        ctx.session.context({ sessionID }),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`ctx.session.context timed out after ${BRIDGE_TIMEOUT_MS} ms`)), BRIDGE_TIMEOUT_MS); }),
      ]).finally(() => clearTimeout(timer));
      if (!Array.isArray(messages)) throw new Error("ctx.session.context gave no message list");
      let forwarded = 0;
      for (const message of messages) {
        if (!message || message.type !== "assistant") continue;
        const content = Array.isArray(message.content) ? message.content : [];
        for (let ordinal = 0; ordinal < content.length; ordinal += 1) {
          const part = content[ordinal];
          if (part && part.type === "text" && typeof part.text === "string" && part.text.trim()) {
            const data = { sessionID, assistantMessageID: message.id, ordinal, text: part.text };
            if (acceptedTexts.get(sessionID)?.has(textKey(data))) continue;
            await forwardText({ type: TEXT_EVENT, data });
            forwarded += 1;
          }
        }
      }
      log({ at: "idle-source-read", sessionID, ok: true, forwarded });
    } catch (error) {
      log({ at: "idle-source-read", sessionID, ok: false, error: String(error).slice(0, 200) });
    }
  };

  ctx.session.hook("experimental.idle", async (input) => {
    log({ at: "idle-entry", sessionID: input.sessionID, t: Date.now() });
    await readSourceTexts(input.sessionID);
    const held = idle.get(input.sessionID) || 0;
    const answer = await asked("experimental.idle", input, await directory(input));
    if (answer.failed) {
      // Claude Code's Stop hook that fails does not hold the turn either: the turn ends
      log({ at: "bridge-error", event: "experimental.idle", error: answer.failed });
      return;
    }
    if (answer.decision !== "deny") return;
    if (held >= idleMax) {
      log({ at: "idle-cap", sessionID: input.sessionID, continues: held });
      return;
    }
    idle.set(input.sessionID, held + 1);
    await ctx.session.synthetic({ sessionID: input.sessionID, text: answer.reason || "a turn-end gate holds this turn", metadata: { source: "agent-gates" } }); // gate:hold
    log({ at: "idle-continued", sessionID: input.sessionID, continues: held + 1 });
  });

  try {
    ctx.shell.hook("create.before", (input) => {
      input.env.AGENTCTL_RUNTIME_HOST = "opencode";
    });
  } catch (error) {
    shellBound = false;
    failures.push(`shell.create.before: ${String(error)}`);
    log({ at: "register", hook: "shell.create.before", ok: false, error: String(error) });
  }

  try {
    registerEditorTools(ctx, directory);
  } catch (error) {
    failures.push(`tool.transform: ${String(error)}`);
    log({ at: "register", hook: "tool.transform", ok: false, error: String(error) });
  }

  const forwardText = (event) => {
    const sessionID = event.data?.sessionID;
    if (typeof sessionID !== "string" || !sessionID) return Promise.resolve();
    const data = { ...event.data };
    return chained(sessionID, async () => {
      const answer = await verdict(TEXT_EVENT, data, await directory(data));
      if (answer.failed) {
        log({ at: "bridge-error", event: TEXT_EVENT, error: answer.failed });
        return;
      }
      if (!acceptedTexts.has(sessionID)) acceptedTexts.set(sessionID, new Set());
      acceptedTexts.get(sessionID).add(textKey(data));
    });
  };
  const forwardSession = (event) => {
    const name = event?.type === "session.created" || event?.type === "session.deleted" ? event.type : "";
    if (!name) return Promise.resolve();
    const data = { sessionID: event.data?.sessionID, ...event.data };
    return chained(data.sessionID, async () => {
      const answer = await verdict(name, data, await directory(data));
      if (answer.failed) log({ at: "bridge-error", event: name, error: answer.failed });
      for (const line of answer.context || []) log({ at: "context", sessionID: data.sessionID, text: line });
      if (name === "session.deleted") acceptedTexts.delete(data.sessionID);
    });
  };
  const forward = (event) => (event?.type === TEXT_EVENT ? forwardText(event) : forwardSession(event));
  try {
    const sub = ctx.event.subscribe(forward);
    if (sub && sub[Symbol.asyncIterator]) {
      // No forward is awaited here: the next event must join its session's chain in the tick it is read.
      (async () => {
        for await (const event of sub) forward(event);
      })().catch((error) => log({ at: "event-stream-error", error: String(error) }));
    }
  } catch (error) {
    log({ at: "register", hook: "event.subscribe", ok: false, error: String(error) });
  }
}

export default {
  id: "agent-gates",
  setup(ctx) {
    const failures = [];
    try {
      install(ctx, failures);
    } catch (error) {
      const reason = `setup threw: ${String(error)}`;
      failures.push(reason);
      try {
        ctx.tool.hook("execute.before", async (input) => {
          log({ at: "refusal", mechanism: "PreToolUse", id: input?.id, tool: input?.tool, reason: "setup threw" });
          refuse(`the agent gates did not set up (${reason}); ${input?.tool} refused`);
        });
      } catch (hookError) {
        failures.push(`no refusing hook could be registered: ${String(hookError)}`);
      }
    }
    writeMarker(failures);
  },
};
