"""Ledger destinations shared by CLI writers and test fixtures.

Resolve the paths at import, as the writers do. Fixtures can redirect the ledgers
without loading the handlers for verification, resolution or gate evaluation.
"""
from pathlib import Path

from lib import config_root

GATE_LOG = config_root.agentctl_gate_log()
TASK_QUALITY_LOG = Path.home() / ".local" / "log" / "claude-task-quality.jsonl"
