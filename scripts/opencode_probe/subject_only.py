"""Subject files that belong to no phase's hash (see ``subject-coverage``): {path: reason}.

Every entry is a file only the end-to-end drive (``scripts/opencode-e2e.py``) exercises, so each one is part of
the e2e hash and of no phase's."""
E2E = "end-to-end drive"

SUBJECT_ONLY: dict[str, str] = {
    "scripts/opencode-e2e.py": E2E,
    "scripts/lib/host_stamp.py": E2E,
    "scripts/lib/opencode_cost.py": E2E,
    "scripts/agent-report.py": E2E,
    "scripts/lib/agent_report/__init__.py": E2E,
    "scripts/lib/agent_report/host_comparison.py": E2E,
    "scripts/lib/agent_report/opencode_defects.py": E2E,
    "scripts/agentctl/cost.py": E2E,
    "scripts/agentctl/cli_dispatch.py": E2E,
    "scripts/agentctl/cli_difficulty.py": E2E,
    "scripts/agentctl/cli_final.py": E2E,
    "scripts/lib/telemetry/store.py": E2E,
    "scripts/lib/telemetry/importer.py": E2E,
    "scripts/lib/telemetry/sync.py": E2E,
    "scripts/lib/telemetry/migrations/013_session_cost.sql": E2E,
}
