"""What the C cases share: one real `spawn-specialist.py --runtime-host opencode` run inside an isolated
harness world.

The world supplies the isolated agent home, the stub provider and a copy of the binary at ``R/bin``.
The spawner is launched as a subprocess with that environment, a ``claude`` stand-in first on PATH (a
launch of it writes ``m-claude-launched`` and fails), the shim installed under ``R/opencode-home`` (the
shipped one, or the harness's inert copy) and an ``opencode.local.toml`` in the agent home that names the
stub. What the child did is read from effects (files under ``R/work``), the stub's request log and the
per-spawn gate log; the child's own event stream is consumed by the spawner and is not read here.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from opencode_probe import core, paths
from opencode_probe.adapter import shared_a as sa
from opencode_probe.child import linked_parent as lp
from opencode_probe.harness import Run, fold_editor_calls

SPAWNER = core.REPO_ROOT / "scripts" / "spawn-specialist.py"
SPAWN_TIMEOUT_S = 240
HOME_DIR = "opencode-home"
WORKDIR = "work"
CLAUDE_MARK = "m-claude-launched"
CLAUDE_STAND_IN = "#!/bin/sh\necho \"$@\" >> {root}/" + CLAUDE_MARK + "\nexit 97\n"
PLAN_TEXT = "# Plan\n\n1. **<<this step>>** do the step.\n"
SETTINGS_REL = "home/.claude-agent/opencode.local.toml"
CREDENTIAL_REL = "cred.txt"


def settings_text(model: str, credential_rel: str | None = None, tier_models: dict[str, str] | None = None) -> str:
    """The per-machine settings of the world: every tier runs ``model`` unless ``tier_models`` names another."""
    lines = ['opencode-provider = { id = "stub", base_url = "http://127.0.0.1:{port}/v1" }']
    lines += [f'opencode-model-{tier} = "{(tier_models or {}).get(tier, model)}"' for tier in ("low", "medium", "high")]
    if credential_rel:
        lines.append('opencode-credential-file = "{root}/' + credential_rel + '"')
    return "\n".join(lines) + "\n"


def call_id(model: str, turn: int) -> str:
    """The id the stub gives the one tool call of a scripted turn."""
    return f"call_{model}_{turn}_0"


def refusal_shown(text: str | None) -> bool:
    """A tool message the runtime refused by permission: its text is one the runtime uses for that."""
    return text is not None and any(t in text for t in paths.RUNTIME_REFUSAL_TEXTS)


@dataclass
class ChildRun:
    root: Path
    spawner_exit: int | None
    stdout: str
    stderr: str
    timed_out: bool
    gate_log: list[dict] = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)
    configs: list[dict] = field(default_factory=list)
    world_env: dict = field(default_factory=dict)
    own_session: str | None = None
    editor_calls: list[dict] = field(default_factory=list)

    def exists(self, rel: str) -> bool:
        return (self.root / rel).exists()

    def claude_launched(self) -> bool:
        return self.exists(CLAUDE_MARK)

    def model_requests(self) -> list[dict]:
        return [r for r in self.requests if "messages" in r]

    def request_tool_lists(self) -> list[list[str]]:
        """The tools each scripted turn's own request offered, in call order -- the twin of
        `harness.Run.request_tool_lists`, needed here because a spawned child's requests arrive on a
        `ChildRun`, not a `Run`."""
        return [sorted(r.get("tools") or []) for r in self.model_requests()]

    def reached_tool_result(self) -> bool:
        """The child got a tool result back: a model request whose messages carry a tool message."""
        return any(m.get("role") == "tool" for r in self.model_requests() for m in (r.get("messages") or []))

    def tool_result_texts(self) -> list[str]:
        seen: list[str] = []
        for r in self.model_requests():
            for m in r.get("messages") or []:
                if m.get("role") == "tool":
                    text = str(m.get("content"))[:300]
                    if text not in seen:
                        seen.append(text)
        return seen

    def tool_text(self, wanted_call_id: str) -> str | None:
        """The text of the tool message for one call, in the last model request that carries it."""
        seen = None
        for r in self.model_requests():
            for m in r.get("messages") or []:
                if m.get("role") == "tool" and m.get("tool_call_id") == wanted_call_id:
                    seen = _text(m.get("content"))
        return seen

    def read(self, rel: str) -> str | None:
        path = self.root / rel
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None

    def ledger(self) -> list[dict]:
        text = self.read("home/.local/log/claude-spawn-costs.jsonl") or ""
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def single_calls(self) -> list[dict]:
        """The rows of the single-call ledger the world wrote: every judge and extractor call of the run."""
        text = self.read("home/.local/log/claude-single-calls.jsonl") or ""
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def transcript(self) -> Path | None:
        """The transcript ``engine_session_binding`` finds for the child's own engine session, resolved
        against the world's agent home and integration directory, not this process's."""
        if not self.own_session:
            return None
        from lib import engine_session_binding

        keys = ("HOME", "CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR", "AGENT_OPENCODE_HOME")
        saved = {k: os.environ.get(k) for k in keys}
        os.environ.update({k: self.world_env[k] for k in keys if k in self.world_env})
        try:
            return engine_session_binding.transcript_for_session(self.own_session)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def summary(self) -> dict:
        return {"spawner_exit": self.spawner_exit, "timed_out": self.timed_out,
                "model_requests": len(self.model_requests()), "stdout_tail": self.stdout[-300:],
                "stderr_tail": self.stderr[-300:], "gate_log_events": sorted({e.get("at") for e in self.gate_log}),
                "claude_launched": self.claude_launched()}


def run_child(h, scenario: dict, *, label: str, kind: str, model: str, inert: bool,
              credential_text: str | None = None, credential_rel: str = CREDENTIAL_REL,
              extra_files: dict[str, str] | None = None, linked: bool = False,
              tier_models: dict[str, str] | None = None, spawn_env: dict[str, str] | None = None,
              grant_add_dirs: list[tuple[str, str]] | None = None) -> ChildRun:
    """One spawner run in a fresh world. ``linked`` first builds a parent engine session at EXECUTING stage 1
    and spawns for that stage (``--session``, ``--stage-index``, ``--state-root``), so the child is a linked
    one with an engine session of its own; ``tier_models`` sets a tier's model apart from ``model``;
    ``spawn_env`` adds to the spawner's, and so the child's, environment; ``grant_add_dirs`` (``linked`` only —
    there is no other path to a custom ``--add-dir``) declares the parent stage's ``[stage.grants] add_dirs``
    as ``(path, mode)`` pairs, ``path`` relative to the world's own root (resolved here, since the root is
    only known once the world exists, after the caller has already built the scenario)."""
    files = {f"{HOME_DIR}/agent-gates/{name}": text for name, text in sa.shim_files(inert=inert).items()}
    files["plan.md"] = PLAN_TEXT
    files["bin/claude"] = CLAUDE_STAND_IN
    files[SETTINGS_REL] = settings_text(model, credential_rel if credential_text is not None else None, tier_models)
    if credential_text is not None:
        files[credential_rel] = credential_text
    files.update(extra_files or {})
    state = str(h.state or core.state_dir())
    env = {"AGENT_OPENCODE_HOME": "{root}/" + HOME_DIR, "AGENT_OPENCODE_PROBE_STATE": state,
           "PATH": "{root}/bin:" + os.environ.get("PATH", "")}
    if linked:
        env.update({k: v for k, v in lp.GATES_OFF.items() if k not in ("AGENTCTL_ADVISOR", "AGENTCTL_LIVE_JUDGES")})
    env.update(spawn_env or {})
    with h.world(scenario, plugin=False, files=files, env=env) as w:
        (w.root / "bin" / "claude").chmod(0o755)
        skill = w.root / "home" / ".claude-agent" / "skills" / kind
        if not skill.exists():
            skill.symlink_to(core.REPO_ROOT / "skills" / "specializations" / kind)
        workdir = w.root / WORKDIR
        workdir.mkdir(exist_ok=True)
        plan = w.root / "plan.md"
        stage_args: list[str] = []
        if linked:
            resolved_grants = ([(str(w.root / rel), mode) for rel, mode in grant_add_dirs]
                               if grant_add_dirs else None)
            plan = lp.start_parent(w.root, workdir, w.env, grant_add_dirs=resolved_grants)
            stage_args = ["--stage-index", str(lp.STAGE), "--session", lp.PARENT,
                          "--state-root", str(lp.state_root(w.root))]
        argv = [sys.executable, str(SPAWNER), "--kind", kind, "--plan", str(plan), *stage_args,
                "--done-criterion", "the child returns a marker", "--criterion-type", "measurable",
                "--effort", "medium", "--workdir", str(workdir),
                "--runtime-host", "opencode", "--model", f"stub/{model}", "--allow-child-outside-project", "probe run root"]
        timed_out = False
        try:
            proc = subprocess.run(argv, env=w.env, cwd=w.root, capture_output=True, text=True,
                                  timeout=SPAWN_TIMEOUT_S)
            exit_code, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            exit_code, out, err, timed_out = None, _text(exc.stdout), _text(exc.stderr), True
        spawns = sorted((w.root / HOME_DIR / "spawns").glob("*"))
        gate_log = [e for d in spawns if (d / "gates.log").is_file()
                    for e in sa.parse_gate_log((d / "gates.log").read_text(encoding="utf-8"))]
        configs = [json.loads((d / "config.json").read_text(encoding="utf-8"))
                   for d in spawns if (d / "config.json").is_file()]
        requests = w.requests()
        own_session = lp.own_session(w.root) if linked else None
        run = Run(label, w.root, argv, w.env_paths(), exit_code, timed_out, out, err, [], [], requests,
                 editor_calls=fold_editor_calls(requests, gate_log))
    h._record(run)
    return ChildRun(w.root, exit_code, out, err, timed_out, gate_log, requests, configs, dict(w.env), own_session,
                     run.editor_calls)


def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else (value or "")
