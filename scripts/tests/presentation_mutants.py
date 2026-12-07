"""Mutants for the pointer-form presentation tests (planview redesign stage 2).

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
        "anchor": 'parts.append(f"DR-V={len(dr_v)}" + labels["derived"])',
        "replacement": 'parts.append(("DR-V=" if locale == "en" else "ДР-V=") '
                       '+ str(len(dr_v)) + labels["derived"])',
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
]
