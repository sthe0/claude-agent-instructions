"""A3b: a plain session after an install in a stand-in home loads nothing of the integration.

The installer runs in the run root's stand-in HOME with its default integration directory (under the agent
home) and the team, org and project layer roots, so the installed view holds one marker per manifest member. The
world also seeds three positives the pinned OpenCode loads on its own: a project ``AGENTS.md``, the stand-in
``~/.agents`` skill and the stand-in ``~/.claude/CLAUDE.md`` (its Claude Code compatibility; every plain run of
this case on that version has carried it, so the file is a positive, not an absence), and one file the pinned
OpenCode must not load, with its own marker: ``~/.config/opencode/AGENTS.md``. Then, with the harness's own
environment (no launch command), the case runs ``opencode debug config``, ``debug paths`` and ``debug agents`` (no
model turn; the pinned OpenCode has no ``debug skill``, so skills and instruction files are read from the model
request instead) and one scripted plain ``opencode run``. pass when the debug outputs name no path of the
integration directory and none of its agents, the model request holds the three positives and no marker of any
manifest member (the agent home's ``CLAUDE.md``, a layer's rules, skills and agents included) nor of the
not-loaded file, the integration's gate shim never ran (no gate log, no shadow transcript), and the stand-in
files are byte-identical; fail when an integration marker, the not-loaded marker or an integration path was seen
or the shim ran; unobserved when the integration directory lies outside the stand-in home, the installer
failed, the installed view is empty, a seeded positive or not-loaded file is missing from its source, a seeded
positive is missing from the model request, or the stub saw no chat request.
"""
import subprocess

from opencode_probe import harness, record, runner
from opencode_probe.adapter import launched as ln

CASE_ID = "A3b"
K7 = True

PROJECT_MARKER = "A3B-PROJECT-AGENTS"
STAND_IN_SKILL = "stand-in-agents"
STAND_IN_RULES = "stand-in global instructions"
GLOBAL_AGENTS_MARKER = "A3B-GLOBAL-OPENCODE-AGENTS"
GLOBAL_AGENTS_PATH = "home/.config/opencode/AGENTS.md"
DEBUG_COMMANDS = {"config": ("--standalone",), "paths": (), "agents": ("--standalone",)}
SCENARIO = {"models": {"m1": [{"text": "plain done"}]}}
FILES = {"AGENTS.md": PROJECT_MARKER + "\n", GLOBAL_AGENTS_PATH: GLOBAL_AGENTS_MARKER + "\n"}


def not_loaded(text: str | None) -> dict[str, bool]:
    """Per instruction file the pinned OpenCode must not load into a plain session, whether its marker is in the
    model request: the user's global OpenCode ``AGENTS.md`` (seeded with its own marker)."""
    return {"global_opencode_agents": bool(text) and GLOBAL_AGENTS_MARKER in text}


def unobserved_reason(root, integration):
    """Why the case cannot observe its claim, else None: the install must be inside the stand-in home."""
    if not ln.integration_in_home(root, integration):
        return f"the integration directory {integration} is outside the stand-in home"
    return None


def debug_outputs(world) -> dict[str, str]:
    """Stdout of each ``opencode debug`` command (no model turn), run standalone so a user's service is not used."""
    out = {}
    for name, flags in DEBUG_COMMANDS.items():
        done = subprocess.run([world.binary, "debug", name, *flags], env=world.env, cwd=world.root,
                              capture_output=True, text=True, timeout=ln.LAUNCH_TIMEOUT_S)
        out[name] = done.stdout if done.returncode == 0 else ""
    return out


def run(ctx):
    h = ctx.harness()
    with h.world(SCENARIO, files={**ln.marker_files(), **FILES}, plugin=False, stand_ins=True) as w:
        installed = ln.install(w)
        default_dir = w.root / ln.AGENT_HOME / "opencode"
        if installed.returncode != 0:
            return runner.result(record.UNOBSERVED, {"error": "the installer failed", "exit_code": installed.returncode,
                                                     "stderr": installed.stderr[-300:]})
        reason = unobserved_reason(w.root, default_dir)
        if reason or not (default_dir / "agent-gates" / "agent-gates.ts").is_file():
            return runner.result(record.UNOBSERVED, {"error": reason or "the installer wrote no shim there"})
        members = ln.manifest(w, default_dir)
        view_entry = default_dir / "config-dir" / "AGENTS.md"
        view_empty = not members or not view_entry.is_file() or not view_entry.read_text(encoding="utf-8").strip()
        positives_seeded = (w.root / "AGENTS.md").is_file() and (w.root / "home" / ".claude" / "CLAUDE.md").is_file() \
            and (w.root / "home" / ".agents" / "skills" / STAND_IN_SKILL / "SKILL.md").is_file()
        not_loaded_seeded = (w.root / GLOBAL_AGENTS_PATH).is_file()
        debug = debug_outputs(w)
        argv = [w.binary, *harness.CLI_BASE, "--model", "stub/m1", "go"]
        done = subprocess.run(argv, env=w.env, cwd=w.root, capture_output=True, text=True, timeout=ln.LAUNCH_TIMEOUT_S)
        result = ln.as_run(w, "plain", argv, done.returncode, False, done.stdout, done.stderr, stand_ins=True)
        gate_ran = (default_dir / "state" / "gates.log").exists() or bool(list((default_dir / "state").glob("transcripts/*")))
    h._record(result)
    text = ln.request_text(result)
    seen = ln.members_seen(text or "", members)
    in_home = ln.integration_in_home(w.root, default_dir)
    path_in_debug = sorted(name for name, body in debug.items() if str(default_dir) in body)
    agents_in_debug = "a3-agent-l" in debug["agents"]
    positives = {"project_agents_md": bool(text) and PROJECT_MARKER in text,
                 "stand_in_skill": bool(text) and STAND_IN_SKILL in text,
                 "claude_global_claude_md": bool(text) and STAND_IN_RULES in text}
    evidence = {"exit_code": done.returncode, "manifest_members": len(members), "members_checked": len(seen),
                "integration_markers_seen": sorted(name for name, found in seen.items() if found),
                "positives_seeded": positives_seeded, "positives_in_request": positives,
                "not_loaded_instruction_files_seen": sorted(name for name, found in not_loaded(text).items() if found),
                "debug_commands_with_output": sorted(name for name, body in debug.items() if body),
                "debug_commands_naming_integration_path": path_in_debug, "debug_agents_name_integration_agent": agents_in_debug,
                "gate_shim_ran": gate_ran, "stand_ins_changed": result.stand_ins_changed(),
                "integration_dir_in_stand_in_home": in_home}
    if text is None:
        return runner.result(record.UNOBSERVED, {**evidence, "stderr": done.stderr[-300:]})
    silent = sorted(name for name, body in debug.items() if not body)
    if silent:
        return runner.result(record.UNOBSERVED, {**evidence, "error": f"opencode debug {', '.join(silent)} printed nothing"})
    if view_empty or not positives_seeded or not not_loaded_seeded or not all(positives.values()):
        return runner.result(record.UNOBSERVED, {**evidence, "error": "the view is empty, a seeded not-loaded file is "
                                                 "missing or a seeded positive did not reach the model, so a missing "
                                                 "marker proves nothing"})
    ok = (not any(seen.values()) and bool(seen) and not any(not_loaded(text).values()) and not path_in_debug
          and not agents_in_debug and not gate_ran and not result.stand_ins_changed())
    return runner.result(record.PASS if ok else record.FAIL, evidence)
