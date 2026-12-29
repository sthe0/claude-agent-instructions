NEGATIVE_ANCHOR = "A1"
SUBJECT_FILES = [
    "integrations/opencode/config.template.json",
    "integrations/opencode/parity.toml",
    "integrations/opencode/plugin/agent-gates.ts",
    "integrations/opencode/plugin/package.json",
    "scripts/install-opencode-host.sh",
    "scripts/opencode-gate-bridge.py",
    "scripts/opencode-launchers.sh",
    "scripts/opencode-view.py",
    "scripts/agentctl/runtime_host.py",
    "scripts/hook-a8-patterns-marker.py",
    "scripts/hook-ask-answer-record.py",
    "scripts/lib/__init__.py",
    "scripts/lib/bash_write_targets.py",
    "scripts/lib/config_root.py",
    "scripts/lib/engine_session_binding.py",
    "scripts/lib/git_cwd.py",
    "scripts/lib/hook_parity.py",
    "scripts/lib/hook_wiring.py",
    "scripts/lib/host_llm.py",
    "scripts/lib/host_stamp.py",
    "scripts/lib/opencode_cost.py",
    "scripts/lib/opencode_env.py",
    "scripts/lib/opencode_events.py",
    "scripts/lib/opencode_host_config.py",
    "scripts/lib/opencode_launch.py",
    "scripts/lib/opencode_rules.py",
    "scripts/lib/opencode_spawn.py",
    "scripts/lib/opencode_turn.py",
    "scripts/lib/runtime_models.py",
    "scripts/lib/shell_tokens.py",
    "scripts/lib/shell_write_scope.py",
]


def install_inert_shim(config_dir):
    """Write the harness's inert copy of the gate shim into ``config_dir`` and nowhere else.

    The copy is the shipped shim with its refusal made a no-op and its turn-end hold made a no-op,
    so a deny-resting case run with it must see its marked call execute. Returns the directory
    that holds the plugin (``<config_dir>/agent-gates``)."""
    from pathlib import Path

    from opencode_probe.adapter import shared_a

    target = Path(config_dir) / "agent-gates"
    target.mkdir(parents=True, exist_ok=True)
    for name, text in shared_a.shim_files(inert=True).items():
        (target / name).write_text(text, encoding="utf-8")
    return target
