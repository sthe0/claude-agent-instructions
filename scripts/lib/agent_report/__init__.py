"""The agent-report views: one module per report, dispatched by `run`."""
from __future__ import annotations

import importlib

# Literal module paths keep the lazy imports visible to the gate's dependency tracer.
_LOADERS = {
    "stats": lambda: importlib.import_module("lib.agent_report.stats"),
    "cost": lambda: importlib.import_module("lib.agent_report.cost"),
    "spawn-outcomes": lambda: importlib.import_module("lib.agent_report.spawn_outcomes"),
    "tool-usage": lambda: importlib.import_module("lib.agent_report.tool_usage"),
    "skill-usage": lambda: importlib.import_module("lib.agent_report.skill_usage"),
    "hooks": lambda: importlib.import_module("lib.agent_report.hooks"),
    "time-profile": lambda: importlib.import_module("lib.agent_report.time_profile"),
    "host-comparison": lambda: importlib.import_module("lib.agent_report.host_comparison"),
    "opencode-defects": lambda: importlib.import_module("lib.agent_report.opencode_defects"),
    "child_start": lambda: importlib.import_module("lib.agent_report.child_start"),
}
VIEWS = {view: view.replace("-", "_") for view in _LOADERS}


def run(view: str, argv: list[str] | None = None) -> int:
    """Run one view's `main` with its own arguments (None = the process's)."""
    module = _LOADERS[view]()
    return module.main(argv)
