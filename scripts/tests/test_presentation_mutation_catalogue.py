"""Runs the presentation mutation catalogue in-suite: one kill test per
catalogued mutant, the unmutated control, and an anchor-uniqueness audit of
the delivery tree — a legitimately duplicated call site makes an old anchor
multi-match (the worktree-remove-force lesson), a leg's exit 5 is the signal,
re-scoping the anchor to the guarded site is the cure, never weakening the
entry."""
from __future__ import annotations

import pytest

import presentation_mutation_control as control

EXPECTED_MUTANTS = (
    "approve_ignores_recorded_locale",
    "approve_missing_manifest_fails_open",
    "approve_skips_pointer_rehash",
    "cap_constant_ignores_basis",
    "changed_set_signature_only",
    "delta_all_floors_inline",
    "delta_drops_stage_register",
    "delta_hides_stage_edits",
    "delta_offered_on_first_presentation",
    "essence_cap_bound_to_full_kind",
    "floor_dropped_from_pointer_essence",
    "floor_fingerprint_reverted_to_text",
    "grants_delta_needs_present_turn_context",
    "legacy_receipt_takes_pointer_path",
    "locale_not_recorded_on_receipt",
    "locale_swaps_machine_tokens",
    "manifest_written_to_plans_dir",
    "r45e_class_essence_falls_back_to_verbatim",
    "stamp_skips_content_regeneration",
    "stamp_skips_manifest_rehash",
)


def test_the_catalogue_names_exactly_the_expected_bounds():
    assert tuple(sorted(m["name"] for m in control.discover())) == EXPECTED_MUTANTS


def test_every_anchor_matches_exactly_once_in_the_delivery_tree():
    for mutant in control.discover():
        text = (control.DEFAULT_ROOT / mutant["file"]).read_text(encoding="utf-8")
        assert text.count(mutant["anchor"]) == 1, (
            f"{mutant['name']}: anchor absent or multi-match in {mutant['file']} — "
            "re-scope the anchor to the guarded site, never weaken the entry"
        )


@pytest.mark.parametrize("name", EXPECTED_MUTANTS)
def test_mutant_is_killed(name):
    assert control.run_mutant(control.DEFAULT_ROOT, name) == control.EXIT_KILLED


def test_the_control_is_green_on_the_unmutated_copy():
    assert control.run_control(control.DEFAULT_ROOT) == control.EXIT_SURVIVED
