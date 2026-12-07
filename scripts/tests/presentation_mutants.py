"""Mutants for the pointer-form presentation tests (planview redesign stages 2-3:
present-side stamping and approve-side containment).

Each entry: the file (repo-relative), an anchor that must occur exactly once in
it, the replacement that breaks the production behaviour in one place, and the
tests that must fail when it is applied. Loaded by presentation_mutation_control.py.
"""

MUTANTS = [
    {
        "name": "stamp_skips_manifest_rehash",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "if hashlib.sha256(on_disk).hexdigest() != hashlib.sha256(data).hexdigest():",
        "replacement": "if False:",
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_stamp_refuses_manifest_hash_mismatch"],
    },
    {
        "name": "stamp_skips_content_regeneration",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "if path.is_file() and path.read_bytes() != data:",
        "replacement": "if False:",
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_stamp_refuses_stale_manifest_content"],
    },
    {
        "name": "locale_swaps_machine_tokens",
        "file": "scripts/agentctl/render.py",
        "anchor": 'parts.append("DR-O=[" + ", ".join(dr_o) + "]")',
        "replacement": 'parts.append(("DR-O=[" if locale == "en" else "ДР-O=[") '
                       '+ ", ".join(dr_o) + "]")',
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_generators_localize_labels_only"],
    },
    {
        "name": "manifest_written_to_plans_dir",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "return _evidence_session_dir(session_id, MANIFEST_LEAF)",
        "replacement": "return _evidence_session_dir(session_id, MANIFEST_LEAF).parent / \"plans\"",
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_manifests_live_in_session_evidence_dir"],
    },
    {
        "name": "locale_not_recorded_on_receipt",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "        locale=locale,\n        manifests=pointer_bindings,",
        "replacement": "        locale=\"\",\n        manifests=pointer_bindings,",
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_receipt_records_presenting_locale_default_en"],
    },
    {
        "name": "floor_dropped_from_pointer_essence",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "missing_floors = [line for line in floor_lines if line not in text]",
        "replacement": "missing_floors = []",
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_essence_floor_survives_pointer_granularity"],
    },
    {
        "name": "approve_skips_pointer_rehash",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "if hashlib.sha256(data).hexdigest() != entry.get(\"sha256\"):",
        "replacement": "if False:",
        "tests": ["scripts/tests/test_manifest_approve_gate.py::"
                  "test_approve_fails_closed_on_altered_manifest"],
    },
    {
        "name": "approve_missing_manifest_fails_open",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "blockers.append(\n"
                  "                f\"the presented essence binds a {entry.get('kind')} manifest that \"\n"
                  "                f\"is missing at {path} — re-present with `agentctl present-plan \"\n"
                  "                \"--kind essence`\"\n"
                  "            )",
        "replacement": "pass",
        "tests": ["scripts/tests/test_manifest_approve_gate.py::"
                  "test_approve_fails_closed_on_missing_manifest"],
    },
    {
        "name": "legacy_receipt_takes_pointer_path",
        "file": "scripts/agentctl/plugins_premise.py",
        "anchor": "if getattr(receipt, \"manifests\", None):",
        "replacement": "if getattr(receipt, \"manifests\", None) is None:",
        "tests": ["scripts/tests/test_manifest_approve_gate.py::"
                  "test_legacy_receipt_keeps_verbatim_containment",
                  "scripts/tests/test_manifest_approve_gate.py::"
                  "test_approve_verifies_pointers_against_current_state"],
    },
    {
        "name": "approve_ignores_recorded_locale",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "locale = getattr(receipt, \"locale\", \"\") or \"en\"",
        "replacement": "locale = \"en\"",
        "tests": ["scripts/tests/test_manifest_approve_gate.py::"
                  "test_approve_regenerates_in_recorded_locale"],
    },
]
