"""Mutants for the pointer-form presentation tests (planview redesign stages 2-3:
present-side stamping, approve-side containment, the stage-4 replan-delta
presentation and per-kind caps).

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
        "name": "floor_fingerprint_reverted_to_text",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "        floor = STAGE_FLOOR_LINE_FMT.format(\n"
                  "            index=s.index, kind=kind, len=len(check),\n"
                  "            digest=hashlib.sha256(check.encode(\"utf-8\")).hexdigest()[:12])",
        "replacement": "        floor = check",
        "tests": ["scripts/tests/test_manifest_presentation.py::"
                  "test_floor_lines_are_fingerprints_not_quotations"],
    },
    {
        "name": "floor_dropped_from_pointer_essence",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "missing_floors = [line for line in floor_lines if line not in rendered]",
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
    # stage 4: the replan-delta presentation and the per-kind caps
    {
        "name": "delta_all_floors_inline",
        "file": "scripts/agentctl/presentation_manifests.py",
        "anchor": "    return visible, entry, line",
        "replacement": "    return floors, entry, line",
        "tests": ["scripts/tests/test_delta_presentation.py::"
                  "test_replan_against_approved_plan_defaults_to_delta"],
    },
    {
        "name": "delta_drops_stage_register",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "        entries.append(register)",
        "replacement": "        pass",
        "tests": ["scripts/tests/test_delta_presentation.py::"
                  "test_replan_against_approved_plan_defaults_to_delta"],
    },
    {
        "name": "delta_hides_stage_edits",
        "file": "scripts/agentctl/plan.py",
        "anchor": "    changed = {s.index for s in new.stages if s != prior.get(s.index)}",
        "replacement": "    changed = set()",
        "tests": ["scripts/tests/test_delta_presentation.py::"
                  "test_display_delta_includes_check_edits_without_grant_growth_and_grant_cuts"],
    },
    {
        "name": "changed_set_signature_only",
        "file": "scripts/agentctl/plan.py",
        "anchor": "        if (new_rules - old_rules) or (new_dirs - old_dirs):",
        "replacement": "        if False:",
        "tests": ["scripts/tests/test_delta_presentation.py::"
                  "test_changed_set_includes_grants_grown_stage",
                  "scripts/tests/test_delta_presentation.py::"
                  "test_grants_grown_stage_at_pointer_granularity"],
    },
    {
        "name": "grants_delta_needs_present_turn_context",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "    superseded = _recorded_superseded(state, plan_sha) or snapshot_sha",
        "replacement": "    superseded = snapshot_sha",
        "tests": ["scripts/tests/test_delta_presentation.py::"
                  "test_delta_receipt_is_essence_kind_and_gates_approve"],
    },
    {
        "name": "delta_offered_on_first_presentation",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "    if not snapshot_sha or snapshot_sha == plan_sha:",
        "replacement": "    if snapshot_sha == \"\":",
        "tests": ["scripts/tests/test_delta_presentation.py::"
                  "test_first_presentation_is_never_delta"],
    },
    {
        "name": "essence_cap_bound_to_full_kind",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": "    cap = (PLAN_PRESENTATION_ESSENCE_CAP_BYTES\n"
                  "           if kind == PLAN_PRESENTATION_KIND_ESSENCE else PLAN_PRESENTATION_RENDERING_CAP_BYTES)",
        "replacement": "    cap = PLAN_PRESENTATION_RENDERING_CAP_BYTES",
        "tests": ["scripts/tests/test_presentation_caps.py::"
                  "test_full_rendering_in_band_refused_while_pointer_essence_passes"],
    },
    {
        "name": "cap_constant_ignores_basis",
        "file": "scripts/agentctl/state.py",
        "anchor": "PLAN_PRESENTATION_ESSENCE_CAP_BYTES = 487424",
        "replacement": "PLAN_PRESENTATION_ESSENCE_CAP_BYTES = 65536",
        "tests": ["scripts/tests/test_presentation_caps.py::"
                  "test_essence_cap_equals_measured_basis"],
    },
    # stage 5: the integration battery's own decision point — an r45e-class
    # wide plan (mandated blocks over the 64 KiB inline cap) must reach the
    # pointer form, never fall back to the verbatim inline checks its blocks
    # cannot fit
    {
        "name": "r45e_class_essence_falls_back_to_verbatim",
        "file": "scripts/agentctl/cli_plan.py",
        "anchor": '        if blocks_mode == "pointer" and gates.plan_presentation_active(state):',
        "replacement": '        if blocks_mode == "pointer" and gates.plan_presentation_active(state) '
                       'and (not _grants_doc or len(render_plan_grants(_grants_doc, fmt="compact")) '
                       '<= PLAN_PRESENTATION_RENDERING_CAP_BYTES):',
        "tests": ["scripts/tests/test_presentation_battery.py::"
                  "test_r45e_class_presented_and_approved_through_manifests"],
    },
]
