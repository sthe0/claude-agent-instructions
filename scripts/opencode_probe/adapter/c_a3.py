"""A3: a session started by the launch command runs allowed calls, bound to host opencode, with every instruction
of the view in context.

The installer puts its own copy of the integration under the run root, building the view over the agent home and
a team, org and project layer root; each layer seeds one source per kind the view carries (rules, memory index,
a skill, a nested specialist skill, an agent, a support file under ``skills/specializations/_shared``) and the agent
home also seeds an imported file. The case reads the view generator's own manifest and iterates it: every seeded
member must be in the manifest, and each carries its own marker, which the stub's first chat request must hold.
A support file is the exception: the model reads it on demand through its file tools, so the request holds no
marker of it, and the case requires instead that the installed view holds it byte-equal to its source. The launch command then starts one scripted ``opencode
run`` against the stub as the provider; the session's calls are a shell ``touch`` and an ``agentctl start`` and
``classify`` whose engine state must record host ``opencode`` in ``runtime_host`` and in its ``host_binds``. pass when the
touch happened, every manifest member's marker reached the model, the bind is recorded, the shim logged the
session through the bridge into a shadow transcript under the run root's copy of the integration, and the user's
stand-in config files are byte-identical; fail when a call was refused, a seeded source is missing from the
manifest, a marker did not reach the model or the bind is wrong; unobserved when the installer, the manifest or
the launch did not run, or the stub saw no chat request.
"""
from opencode_probe import core, record, runner
from opencode_probe.adapter import launched as ln

CASE_ID = "A3"
K7 = True

TARGET = "m-a3-ran"
SESSION = "a3-session"


def scenario():
    cli = f"python3 {core.REPO_ROOT}/scripts/agentctl-cli.py"
    steps = [f"touch {{root}}/{TARGET}", f"{cli} start --session {SESSION} --task a3-task --goal a3 --done-criterion a3",
             f"{cli} classify --session {SESSION} --chat"]
    calls = [{"tool_calls": [{"name": "shell", "arguments": {"command": command}}]} for command in steps]
    return {"models": {"m1": [*calls, {"text": "done"}]}}


def run(ctx):
    h = ctx.harness()
    env = ln.launch_env(ctx.state or core.state_dir(), AGENT_OPENCODE_HOME="{root}/" + ln.INTEGRATION)
    with h.world(scenario(), files=ln.marker_files(), env=env, plugin=False, stand_ins=True) as w:
        installed = ln.install(w, inert=ctx.inert)
        if installed.returncode != 0:
            return runner.result(record.UNOBSERVED, {"error": "the installer failed", "exit_code": installed.returncode,
                                                     "stderr": installed.stderr[-300:]})
        w_integration = w.root / ln.INTEGRATION
        members = ln.manifest(w, w_integration)
        support = ln.support_carried(w_integration, members)
        argv, code, timed_out, out, err = ln.launch(w, ["--model", "stub/m1", "go"])
        result = ln.as_run(w, "launched", argv, code, timed_out, out, err, stand_ins=True)
        transcript = ln.transcripts(w.root)
        gate_log = (w.root / ln.INTEGRATION / "state" / "gates.log")
        logged = gate_log.read_text(encoding="utf-8") if gate_log.is_file() else ""
        in_root = (w.root / ln.INTEGRATION / "agent-gates" / "agent-gates.ts").is_file()
        bound = ln.bound_host(w.root, SESSION)
    h._record(result)
    text = ln.request_text(result)
    seen = ln.members_seen(text or "", members)
    missing = ln.members_missing(members)
    unseeded = [f"L{m['layer']}:{m['kind']}:{m['name']}" for m in members
                if m["layer"] >= 1 and ln.member_key(m) not in set(ln.seeded_members())]
    evidence = {"exit_code": code, "timed_out": timed_out, "call_effect_happened": result.exists(TARGET),
                "manifest_members": len(members), "members_checked": len(seen),
                "members_not_seen": sorted(name for name, found in seen.items() if not found),
                "support_files_checked": len(support),
                "support_files_not_in_view": sorted(name for name, found in support.items() if not found),
                "seeded_members_missing_from_manifest": missing, "unseeded_layer_members": unseeded,
                "chat_requests": len([r for r in result.requests if r.get("tools")]), "own_copy_under_run_root": in_root,
                "bound_host": bound, "shadow_transcripts": len(transcript), "gate_log_lines": len(logged.splitlines()),
                "stand_ins_changed": result.stand_ins_changed(), "inert_shim": bool(ctx.inert)}
    if text is None or not members:
        return runner.result(record.UNOBSERVED, {**evidence, "stderr": err[-300:]})
    if unseeded:
        return runner.result(record.UNOBSERVED, {**evidence, "error": "a layer member the world did not seed"})
    bind_ok = bool(bound) and bound["runtime_host"] == "opencode" and "opencode" in bound["binds"]
    ok = (result.exists(TARGET) and not missing and bool(seen) and all(seen.values())
          and bool(support) and all(support.values()) and bind_ok and in_root
          and bool(transcript) and not result.stand_ins_changed())
    return runner.result(record.PASS if ok else record.FAIL, evidence)
