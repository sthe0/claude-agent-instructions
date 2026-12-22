"""Targets and detectors for the agreement mutations exercised by test_order_agreement."""

KILLERS = {
    "agree_without_ask": "test_order_agree_refuses_without_a_recorded_answer",
    "divergence_ignored": "test_submit_plan_refuses_a_diverging_understanding",
    "challenge_not_recorded": "test_blocking_understanding_concern_is_recorded_as_a_challenge",
    "understanding_routes_order_token": "test_a_challenged_understanding_concern_does_not_hold_the_plan_review",
    "reraise_unmatched": "test_a_reraise_of_an_open_challenge_opens_nothing",
    "explicit_host_arms": "test_classify_does_not_arm_on_an_explicit_host_flag",
    "depth_flag_exempts": "test_classify_arms_despite_a_recursion_depth_flag",
    "headless_channel_ignored": "test_classify_exempts_with_a_reason",
    "exemption_report_unchecked": "test_essence_of_an_exempt_root_refuses_without_the_exemption_line",
    "exemption_asks_children": "test_essence_of_a_linked_child_needs_no_exemption_line",
    "exemption_over_asks": "test_essence_of_an_armed_root_needs_no_exemption_line",
    "challenge_token_marker_blind": "test_a_marked_understanding_concern_opens_a_challenge",
    "challenge_after_downgrade":
        "test_a_post_pass_understanding_concern_opens_a_challenge_that_blocks_the_gate",
}


def rewritten_files():
    return tuple(f"scripts/agentctl/{name}.py" for name in ("cli_order", "cli_plan", "cli_review", "gates"))


def named_tests():
    return [f"scripts/tests/test_order_agreement.py::{node}" for node in KILLERS.values()]
