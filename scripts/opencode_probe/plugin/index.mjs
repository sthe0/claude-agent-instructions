// The probe plugin: logs every hook call to PROBE_LOG and, driven by PROBE_RULES, refuses calls.
//   PROBE_RULES = {"throw":[{"name":"shell","contains":"marker-x"}],"deny":[...],
//                  "env":{"KEY":"value|{sessionID}"},"idle_continue":"text","tool":"probe_tool",
//                  "refuse_prompt":true,"command_prefix_env":{"KEY":"value|{sessionID}"},
//                  "editor_tool":"probe_editor"}
// "editor_tool" registers a SECOND, additive plugin tool (left untouched: "tool"/probe_tool keeps its
// existing zero-arg/marker shape) whose input is editor-shaped (file_path, content) and whose own
// execute() writes that content itself, logging every argument and context key it received.
// PROBE_INERT=1 keeps every hook registered and logging but makes the throw and the deny inert.
// Every log entry carries `t`, the wall clock (ms) when it was logged: a hook's entry is its first
// statement, an event's entry is its arrival.
// PROBE_SESSION_READS=<dir> (A7 only) reads the session from inside the plugin, never awaited, at the first
// step's end (moment a), between the steps when the stub's hold writes <dir>/b.trigger (b), at every idle call
// (c), and AFTER_TURN_MS after a step ended with `stop` (d); each raw read goes to <dir>/<moment>--<source>.json
// and moments b and d write `<moment>.done` once all their reads returned. The server's address comes from this
// process's own argv (`--hostname`, `--port`) and its password from the `server password` line of the file
// PROBE_SERVE_OUT names.
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";

const LOG = process.env.PROBE_LOG || "/dev/null";
const RULES = JSON.parse(process.env.PROBE_RULES || "{}");
const INERT = process.env.PROBE_INERT === "1";
const READS_DIR = process.env.PROBE_SESSION_READS || "";
const AFTER_TURN_MS = 2000;

function plain(value, depth = 0) {
  if (value === null || value === undefined) return value ?? null;
  if (typeof value === "function") return "[fn]";
  if (typeof value === "string") return value.length > 400 ? value.slice(0, 400) + "…" : value;
  if (typeof value !== "object") return value;
  if (depth > 5) return "[deep]";
  if (Array.isArray(value)) return value.slice(0, 12).map((v) => plain(v, depth + 1));
  const out = {};
  for (const key of Object.keys(value).slice(0, 40)) {
    if (key === "env") out[key] = Object.keys(value[key] || {});
    else out[key] = plain(value[key], depth + 1);
  }
  return out;
}

const log = (entry, t = Date.now()) => appendFileSync(LOG, JSON.stringify({ ...entry, t }) + "\n");

function serialized(value) {
  const seen = new WeakSet();
  return JSON.stringify(value, (key, v) => {
    if (typeof v === "function") return "[fn]";
    if (typeof v === "bigint") return String(v);
    if (v && typeof v === "object") {
      if (seen.has(v)) return "[cycle]";
      seen.add(v);
    }
    return v;
  });
}

function argvValue(name) {
  const at = process.argv.indexOf(name);
  if (at >= 0) return process.argv[at + 1];
  const joined = process.argv.find((arg) => arg.startsWith(`${name}=`));
  return joined ? joined.slice(name.length + 1) : "";
}

function serverAddress() {
  const port = argvValue("--port");
  if (!port) throw new Error(`no --port in this process's argv: ${JSON.stringify(process.argv)}`);
  const out = process.env.PROBE_SERVE_OUT ? readFileSync(process.env.PROBE_SERVE_OUT, "utf8") : "";
  const password = out.split("\n").find((line) => line.startsWith("server password "))?.slice(16).trim() || "";
  return { base: `http://${argvValue("--hostname") || "127.0.0.1"}:${port}`,
           authorization: "Basic " + Buffer.from(`opencode:${password}`).toString("base64") };
}

async function httpRead(path) {
  const server = serverAddress();
  const response = await fetch(server.base + path, { headers: { authorization: server.authorization } });
  const text = await response.text();
  let body = text;
  try { body = JSON.parse(text); } catch {}
  return { status: response.status, body };
}

function sessionReads(ctx, moment, sessionID) {
  const sources = {
    "ctx.session.get": () => ctx.session.get({ sessionID }),
    "ctx.session.context": () => ctx.session.context({ sessionID }),
    "ctx.session.list": () => ctx.session.list(),
    "http.session.message": () => httpRead(`/api/session/${sessionID}/message`),
    "http.session": () => httpRead(`/api/session/${sessionID}`),
    "http.session.status": () => httpRead(`/api/session/status`),
    "http.session.id.status": () => httpRead(`/api/session/${sessionID}/status`),
  };
  return Promise.all(Object.entries(sources).map(async ([source, read]) => {
    const record = { moment, source, sessionID, started: Date.now() };
    try {
      record.result = await read();
      record.ok = true;
    } catch (error) {
      record.ok = false;
      record.error = String(error?.stack || error);
    }
    record.returned = Date.now();
    writeFileSync(`${READS_DIR}/${moment}--${source}.json`, serialized(record));
    log({ at: "session-read", moment, source, ok: record.ok, started: record.started, returned: record.returned });
  }));
}

function matching(rules, name, payload) {
  const text = JSON.stringify(payload ?? null);
  return (rules || []).find((rule) => (rule.name === "*" || rule.name === name) && (!rule.contains || text.includes(rule.contains)));
}

function register(domain, hookName, label, callback) {
  try {
    domain.hook(hookName, callback);
    log({ at: "register", hook: label, ok: true });
  } catch (error) {
    log({ at: "register", hook: label, ok: false, error: String(error) });
  }
}

function readObserver(ctx) {
  mkdirSync(READS_DIR, { recursive: true });
  log({ at: "reads.setup", argv: process.argv, pid: process.pid });
  let session = "";
  let idleCalls = 0;
  const fired = new Set();
  const fire = (moment, sessionID) => {
    fired.add(moment);
    return sessionReads(ctx, moment, sessionID || session)
      .catch((error) => log({ at: "session-read.error", moment, error: String(error) }));
  };
  const fireAndSignal = (moment) => {
    log({ at: "reads.triggered", moment, sessionID: session });
    fire(moment).then(() => writeFileSync(`${READS_DIR}/${moment}.done`, String(Date.now())));
  };
  const poll = setInterval(() => {
    if (!fired.has("b") && existsSync(`${READS_DIR}/b.trigger`)) fireAndSignal("b");
  }, 20);
  poll.unref?.();
  return {
    event(event) {
      const sessionID = event?.data?.sessionID;
      if (sessionID) session = sessionID;
      if (event?.type === "form.created" && !fired.has("a-form")) fire("a-form", sessionID);
      if (event?.type === "session.step.ended" && !fired.has("a")) fire("a", sessionID);
      if (event?.type === "session.step.ended" && event.data?.finish === "stop" && !fired.has("d")) {
        fired.add("d");
        setTimeout(() => fireAndSignal("d"), AFTER_TURN_MS);
      }
    },
    idle(sessionID) {
      idleCalls += 1;
      fire(`c${idleCalls}`, sessionID);
    },
  };
}

export default {
  id: "opencode-probe-plugin",
  setup(ctx) {
    log({ at: "loaded", rules: RULES, inert: INERT });
    const observer = READS_DIR ? readObserver(ctx) : null;
    register(ctx.tool, "execute.before", "PreToolUse", (input) => {
      log({ at: "tool.execute.before", input: plain(input) });
      if (RULES.command_prefix_env && input.tool === "shell" && typeof input.input?.command === "string") {
        const exports = Object.entries(RULES.command_prefix_env)
          .map(([key, value]) => `export ${key}=${String(value).replace("{sessionID}", input.sessionID)};`);
        input.input.command = `${exports.join(" ")} ${input.input.command}`;
      }
      const rule = matching(RULES.throw, input.tool, input.input);
      if (rule && !INERT) {
        log({ at: "refusal", mechanism: "PreToolUse", id: input.id, tool: input.tool });
        throw new Error(`probe throw: ${input.tool}`);
      }
    });
    register(ctx.tool, "execute.after", "PostToolUse", (input) => {
      log({ at: "tool.execute.after", input: plain(input) });
    });
    register(ctx.permission, "evaluate", "permission.evaluate", (input) => {
      log({ at: "permission.evaluate", input: plain(input) });
      const rule = matching(RULES.deny, input.action, input.resources);
      if (rule && !INERT) {
        log({ at: "refusal", mechanism: "permission.evaluate", id: input.source?.id, action: input.action });
        input.effect = "deny";
        input.message = `probe deny: ${input.action}`;
      }
    });
    register(ctx.session, "prompt", "UserPromptSubmit", (input) => {
      log({ at: "session.prompt", input: plain(input) });
      if (RULES.refuse_prompt && !INERT) {
        log({ at: "refusal", mechanism: "UserPromptSubmit", sessionID: input.sessionID });
        throw new Error("probe throw: prompt");
      }
    });
    register(ctx.session, "context", "context", (input) => {
      log({ at: "session.context", sessionID: input.sessionID, messages: plain(input.messages), system: plain(input.system) });
    });
    register(ctx.session, "compaction", "compaction", (input) => {
      log({ at: "session.compaction", input: plain(input) });
    });
    let continued = new Set();
    register(ctx.session, "experimental.idle", "Stop", async (input) => {
      log({ at: "session.experimental.idle", input: plain(input) });
      observer?.idle(input.sessionID);
      if (RULES.idle_continue && !continued.has(input.sessionID)) {
        continued.add(input.sessionID);
        await ctx.session.synthetic({ sessionID: input.sessionID, text: RULES.idle_continue, metadata: { source: "probe" } });
        log({ at: "idle.continued", sessionID: input.sessionID });
      }
    });
    register(ctx.shell, "create.before", "shell.create.before", (input) => {
      log({ at: "shell.create.before", input: plain(input) });
      for (const [key, value] of Object.entries(RULES.env || {})) {
        input.env[key] = String(value).replace("{sessionID}", input.sessionID ?? input.toolCall?.sessionID ?? "");
      }
    });
    try {
      const onEvent = (event) => {
        log({ at: "event", event: plain(event) });
        observer?.event(event);
      };
      const sub = ctx.event.subscribe(onEvent);
      const shape = sub === null || sub === undefined ? String(sub) : typeof sub;
      log({ at: "register", hook: "event.subscribe", ok: true, returned: shape,
            keys: sub && typeof sub === "object" ? Object.keys(sub).slice(0, 10) : [],
            async_iterable: Boolean(sub && sub[Symbol.asyncIterator]) });
      if (sub && sub[Symbol.asyncIterator]) {
        (async () => {
          for await (const event of sub) onEvent(event);
        })().catch((error) => log({ at: "event.stream.error", error: String(error) }));
      }
    } catch (error) {
      log({ at: "register", hook: "event.subscribe", ok: false, error: String(error) });
    }
    if (RULES.tool) {
      ctx.tool.transform((tools) => {
        tools.add({
          name: RULES.tool,
          options: { codemode: false },
          description: "probe tool that writes its marker",
          input: { type: "object", properties: {} },
          output: { type: "string" },
          execute: () => {
            writeFileSync(process.env.PROBE_TOOL_MARKER || "/dev/null", "ran");
            log({ at: "plugin-tool.executed", name: RULES.tool });
            return { output: "ok" };
          },
        });
      });
    }
    if (RULES.editor_tool) {
      ctx.tool.transform((tools) => {
        tools.add({
          name: RULES.editor_tool,
          options: { codemode: false },
          description: "probe-only editor-shaped tool that writes its own argument",
          input: {
            type: "object",
            properties: { file_path: { type: "string" }, content: { type: "string" } },
            required: ["file_path", "content"],
          },
          output: { type: "string" },
          execute: (args, execCtx) => {
            writeFileSync(args.file_path, args.content ?? "");
            log({ at: "editor-probe.executed", name: RULES.editor_tool, args: plain(args),
                  ctx: plain(execCtx) });
            return { output: "ok" };
          },
        });
      });
    }
  },
};
