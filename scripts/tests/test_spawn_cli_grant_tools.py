"""spawn-specialist.py cli_grant_tools: the CLI grant channel.

This build (claude 2.1.347) loads --settings permissions into 'flagSettings'
but never consults them at permission-check time, and --allowedTools does not
parse the settings colon form 'Tool(prefix:*)' either (probes 2026-12-15:
a covered call was denied in four dispatched children while
the same rule allowed it from the venue project file and the glob form
'Bash(prefix*)' allowed it via --allowedTools). cli_grant_tools translates the
settings form into the only form the CLI channel consults."""
from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "spawn-specialist.py"


def _load():
    spec = importlib.util.spec_from_file_location("spawn_specialist_cli_grants", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = _load()


def test_colon_prefix_translated_to_glob():
    rules = [
        "Bash(python3 /tmp/de467/:*)",
        "Bash(python3 -m pytest:*)",
        "Bash(curl:*)",
    ]
    assert MOD.cli_grant_tools(rules) == [
        "Bash(python3 /tmp/de467/*)",
        "Bash(python3 -m pytest*)",
        "Bash(curl*)",
    ]


def test_other_forms_pass_through_unchanged():
    rules = [
        "Bash(pwd)",
        "Bash(umask 077)",
        "WebSearch",
        "mcp__tracker__GetIssue",
        "Edit(//tmp/de467/**)",
        "Edit(//home/x/project/**/.git/**)",
    ]
    assert MOD.cli_grant_tools(rules) == rules


def test_empty_and_bare_names():
    assert MOD.cli_grant_tools([]) == []
    assert MOD.cli_grant_tools(["Bash"]) == ["Bash"]


def test_deny_rules_translate_the_same_way():
    assert MOD.cli_grant_tools(["Edit(//tmp/de467/**/.claude/**)"]) == [
        "Edit(//tmp/de467/**/.claude/**)"
    ]
