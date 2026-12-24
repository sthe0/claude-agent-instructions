"""Planted defects for the order-understanding tests: proof that a test goes red.

A test that has only ever passed proves nothing about its own sensitivity. Each mutant
below plants ONE real defect in the production code under test, by monkeypatching, and a
test earns trust only when the suite fails with the mutant active. The mutant is chosen by
the environment variable `ORDER_AGREEMENT_MUTANT`, so a subprocess (or a person at the
shell) can run the same test file twice: once clean, once mutated.

    ORDER_AGREEMENT_MUTANT=verdict_unchecked python3 -m pytest scripts/tests/test_order_understanding.py

The table is closed. An unknown name, or a mutant whose target no longer exists, ends the
run with exit code 4 (a usage error) instead of letting the suite pass unmutated — a
mutant that silently does nothing would read as a test that "caught" nothing and then as
a green control. Exit 1 is reserved for what the mutant is for: a test failed.

To add a mutant, add a row to MUTANTS and a test that goes red under it; the other order-
agreement stages share this harness. A mutant is only killable if:

  * the targeted test module installs the plant itself — `from order_agreement_mutants
    import mutant` (an autouse fixture), or its own autouse fixture that calls
    `apply_active_mutant(monkeypatch)`; conftest does not do it for you;
  * the production code calls the patched function through a module global or attribute,
    and the test reaches it the same way (`submission.fn(...)`, never `from submission
    import fn`, which freezes the original before the plant);
  * the assertion that kills it runs in-process, in the plant's own interpreter — a test
    that shells out to a subprocess never sees the monkeypatch, so a subprocess test is
    never a mutant target.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ENV = "ORDER_AGREEMENT_MUTANT"
USAGE_ERROR = 4


def _verdict_unchecked(mp):
    """The submission seam stops grading a proposal's verdict against PROPOSAL_VERDICTS."""
    mp.setattr("agentctl.submission._invalid_verdicts", lambda proposals: [], raising=True)


def _digest_ignores_constraints(mp):
    """understanding_digest stops hashing the constraint (`K:<id>`) parts."""
    from agentctl import plan

    original = plan.understanding_parts
    mp.setattr(
        plan,
        "understanding_parts",
        lambda doc: {k: v for k, v in original(doc).items() if not k.startswith("K:")},
        raising=True,
    )


def _completeness_unchecked(mp):
    """The completeness grade reports nothing for an incomplete understanding."""
    mp.setattr(
        "agentctl.submission.order_understanding_completeness_violations",
        lambda meta: [],
        raising=True,
    )


def _place_contributes_when_empty(mp):
    """order_place / order_scope add the understanding even when the order states none,
    which moves the key of every order that predates it."""
    mp.setattr("agentctl.plan._understanding_empty", lambda order: False, raising=True)


def _order_review_unbound(mp):
    """A standing order review no longer has to be about the understanding now presented."""
    mp.setattr("agentctl.gates._order_review_binds", lambda review, digest: True, raising=True)


def _order_anchor_unchecked(mp):
    """An order rendering is no longer held to show exactly the order's items as anchors."""
    mp.setattr("agentctl.cli_plan._order_anchor_problems", lambda doc, text: ([], []), raising=True)


def _order_receipt_unbound(mp):
    """An order receipt is recorded without the understanding digest it stands for."""
    mp.setattr("agentctl.cli_plan._order_receipt_understanding", lambda digest: None, raising=True)


def _order_stale_draft_presented(mp):
    """present-plan --kind order stops checking that the draft is the one order-submit recorded."""
    mp.setattr("agentctl.cli_plan._draft_is_submitted", lambda state, digest: True, raising=True)


def _agree_without_ask(mp):
    """order-agree stops requiring a recorded user answer choosing the marked option."""
    mp.setattr("agentctl.cli_order._agreement_ask_answered", lambda state_file, since, marker: (True, True),
               raising=True)


def _divergence_ignored(mp):
    """The gate stops noticing that the plan's understanding differs from the agreed one."""
    mp.setattr("agentctl.gates._agreement_divergence", lambda agreed, current: [], raising=True)


def _challenge_not_recorded(mp):
    """A blocking `understanding:` concern is no longer taken up as a challenge."""
    mp.setattr("agentctl.cli_review._record_understanding_challenges",
               lambda *a, **k: None, raising=True)


def _understanding_routes_order_token(mp):
    """The `understanding:` concern token is routed as `order:`, so it is never a challenge."""
    mp.setattr("agentctl.gates.UNDERSTANDING_TOKEN", "order:", raising=True)


def _reraise_unmatched(mp):
    """A re-raise (`re:<id>`) no longer finds the challenge it restates."""
    mp.setattr("agentctl.gates.challenge_for_restatement", lambda state, restates: None, raising=True)


def _explicit_host_arms(mp):
    """Classify arms on whatever host was named, not on the host observed in the environment."""
    mp.setattr("agentctl.cli_plan._arming_host", lambda: "claude", raising=True)


def _depth_flag_exempts(mp):
    """A caller-supplied recursion depth on the session exempts it from the gate."""
    mp.setattr("agentctl.cli_plan._spawned_child", lambda state: state.recursion_depth >= 1, raising=True)


def _headless_channel_ignored(mp):
    """A configured headless delivery channel no longer exempts the session."""
    mp.setattr("agentctl.cli_plan._headless_channel", lambda: False, raising=True)


_SCRIPTS = Path(__file__).resolve().parent.parent
_script_modules: dict = {}


def script_module(filename: str):
    """The hyphenated script `scripts/<filename>` loaded once as a module, so that a test
    and a mutant patch the same object."""
    if filename not in _script_modules:
        name = "oa_" + Path(filename).stem.replace("-", "_")
        spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        _script_modules[filename] = module
    return _script_modules[filename]


def _rejected_proposal_filtered(mp):
    """A base-<s> section stops listing the rejected proposals."""
    from agentctl import render

    original = render._base_edge_proposals
    mp.setattr(render, "_base_edge_proposals",
               lambda doc, service: [p for p in original(doc, service) if p.verdict != "reject"],
               raising=True)


def _unit_base_omits_proposals(mp):
    """The unit:base bundle stops inlining the order's understanding."""
    mp.setattr("agentctl.render.render_order_understanding_md", lambda doc: [], raising=True)


def _draft_walk_empty(mp):
    """The driver's walk of an order draft has no unit to review."""
    mp.setattr(script_module("plan-review-topological.py"), "draft_walk",
               lambda: {"levels": []}, raising=True)


def _agreed_label_unconditional(mp):
    """The user-agreed label appears whatever digest was passed."""
    mp.setattr("agentctl.render._agreement_matches", lambda doc, agreed: True, raising=True)


def _agreed_digest_not_forwarded(mp):
    """The driver's spawn of unit:base is not told the agreement digest."""
    mp.setattr(script_module("plan-review-topological.py"), "forwarded_unit_digest",
               lambda digest: None, raising=True)


def _pair_digest_not_forwarded(mp):
    """The driver's spawn of a base-<s> pair is not told the agreement digest."""
    mp.setattr(script_module("plan-review-topological.py"), "forwarded_pair_digest",
               lambda digest: None, raising=True)


def _driver_agreement_unread(mp):
    """The driver never reads the agreement digest from `agentctl status`."""
    mp.setattr(script_module("plan-review-topological.py").Driver, "read_agreement",
               lambda self: None, raising=True)


def _spawner_digest_dropped(mp):
    """The spawner accepts --agreed-understanding but never hands it to the renderer."""
    spawner = script_module("spawn-specialist.py")
    original = spawner.build_site_prompt

    def dropping(*args, **kwargs):
        kwargs.pop("agreed_understanding", None)
        return original(*args, **kwargs)

    mp.setattr(spawner, "build_site_prompt", dropping, raising=True)


def _spawner_refuses_draft(mp):
    """The spawner no longer recognizes a stageless order draft."""
    mp.setattr(script_module("spawn-specialist.py"), "load_order_draft",
               lambda path: (None, True), raising=True)


def _draft_recorded_as_topo(mp):
    """The driver records a draft's verdict under scope topo:unit:base, not order."""
    driver = script_module("plan-review-topological.py")
    original = driver.record_argv

    def as_topo(*args, **kwargs):
        kwargs["draft"] = False
        return original(*args, **kwargs)

    mp.setattr(driver, "record_argv", as_topo, raising=True)


def _draft_coverage_rendered(mp):
    """The base node of an order draft prints the empty coverage map again."""
    from agentctl import render

    mp.setattr(
        render, "_meta_node_lines",
        lambda doc: (render.render_meta_md(doc) + render.render_order_md(doc)
                     + render.render_order_understanding_md(doc)
                     + render.render_order_coverage_md(doc)),
        raising=True,
    )


def _exemption_report_unchecked(mp):
    """present-plan --kind essence owes no exemption line from any session."""
    mp.setattr("agentctl.cli_plan._required_exemption_line", lambda state: "", raising=True)


def _exemption_asks_children(mp):
    """A child session with a host or hook reason is asked for the exemption line too."""
    from agentctl import cli_plan

    def asks(state):
        reason = state.order_agreement_exemption
        return f"[order-exempt: {reason}]" if reason in cli_plan._ROOT_REPORTED_EXEMPTIONS else ""

    mp.setattr(cli_plan, "_required_exemption_line", asks, raising=True)


def _exemption_over_asks(mp):
    """An armed session, or one with no recorded reason, is asked for the line as well."""
    mp.setattr("agentctl.cli_plan._required_exemption_line",
               lambda state: f"[order-exempt: {state.order_agreement_exemption}]", raising=True)


def _challenge_token_marker_blind(mp):
    """The part token after a reviewer's `C<n>:` marker is no longer read."""
    from agentctl import gates

    original = gates._concern_part_token
    mp.setattr(gates, "_concern_part_token",
               lambda text, *, after_marker=False: original(text), raising=True)


def _challenge_after_downgrade(mp):
    """Challenges are recorded only from the concerns that opened in the ledger."""
    import dataclasses

    from agentctl import cli_review

    original = cli_review._record_understanding_challenges

    def opened_only(state, review, cp, ids):
        kept = [(pc, cid) for pc, cid in zip(cp.parsed, ids)
                if state.concern_ledger[cid].status == cli_review.CONCERN_OPEN]
        original(state, review, dataclasses.replace(cp, parsed=[pc for pc, _ in kept]),
                 [cid for _, cid in kept])

    mp.setattr(cli_review, "_record_understanding_challenges", opened_only, raising=True)


def _agreed_forwarded_on_draft(mp):
    """The driver reads the agreement digest for an order-draft walk as for a staged one."""
    driver = script_module("plan-review-topological.py")
    original = driver.Driver.read_agreement

    def forwarding(self):
        draft, self.draft = self.draft, False
        try:
            return original(self)
        finally:
            self.draft = draft

    mp.setattr(driver.Driver, "read_agreement", forwarding, raising=True)


def _digest_proposal_partial(mp):
    """A proposal part of the understanding digest hashes only its id and verdict."""
    import hashlib

    from agentctl import plan

    original = plan.understanding_parts

    def partial(doc):
        parts = original(doc)
        order = doc.meta.order
        for p in order.proposals if order is not None else ():
            name = f"P:{p.id}"
            parts[name] = hashlib.sha256(repr((name, p.verdict)).encode("utf-8")).hexdigest()
        return parts

    mp.setattr(plan, "understanding_parts", partial, raising=True)


def _seam_unwired(mp):
    """order-submit stops checking the proposal tables for well-formedness."""
    mp.setattr("agentctl.cli_order.order_understanding_violations", lambda meta: [], raising=True)
    mp.setattr("agentctl.submission._order_understanding_violations", lambda meta: [], raising=True)


def _pair_proposal_clause_omitted(mp):
    """The C3 of a base-<s> pair no longer says the stage realizes no rejected proposal."""
    from agentctl import render

    original = render._pair_conditions

    def without_clause(doc, base, service):
        texts = original(doc, base, service)
        if base == render.PAIR_BASE_NODE:
            texts[2] = texts[2].split("; ")[0]
        return texts

    mp.setattr(render, "_pair_conditions", without_clause, raising=True)


def _adopted_proposal_unfiltered(mp):
    """A base-<s> section lists every proposal, not only those bearing on its edge."""
    mp.setattr("agentctl.render._base_edge_proposals",
               lambda doc, service: list(doc.meta.order.proposals), raising=True)


def _no_search_record(mp):
    """A none type entry is accepted for a search the session never recorded."""
    mp.setattr("agentctl.cli_order._search_recorded", lambda state, search_id: True, raising=True)


def _correction_unrecorded(mp):
    """order-agree drops the user's correction of the reconstruction."""
    mp.setattr("agentctl.cli_order._agreed_correction", lambda args: "", raising=True)


def _binding_decision_unrecorded(mp):
    """order-agree drops the user's decisions on the binding conditions."""
    mp.setattr("agentctl.cli_order._agreed_binding_decisions", lambda decisions: [], raising=True)


def _old_form_estimate_unhashed(mp):
    """An old-form order's digest stops covering its planning_estimate part."""
    from agentctl import plan

    original = plan.understanding_parts
    mp.setattr(
        plan, "understanding_parts",
        lambda doc: {k: v for k, v in original(doc).items()
                     if k != "planning_estimate" or plan.is_two_sided(doc.meta.order)},
        raising=True,
    )


def _executor_side_digested(mp):
    """The agreed digest also covers the executor side's parts."""
    from agentctl import plan

    original = plan.understanding_parts
    mp.setattr(plan, "understanding_parts",
               lambda doc: {**original(doc), **plan.executor_side_parts(doc)}, raising=True)


def _new_parts_always_digested(mp):
    """An old-form order's agreed digest also counts the customer-side parts, empty."""
    from agentctl import plan

    original = plan.understanding_parts

    def with_empty_customer_side(doc):
        parts = original(doc)
        if not plan.is_two_sided(doc.meta.order):
            names = ("step", "missing", "product", "criterion_type")
            parts.update(plan._hash_parts({f"S:{name}": "" for name in names}))
        return parts

    mp.setattr(plan, "understanding_parts", with_empty_customer_side, raising=True)


def _executor_parts_in_understanding(mp):
    """A new-form order's agreed digest counts its requirements, proposals and constraints again."""
    from agentctl import plan

    original = plan.understanding_parts

    def with_executor_items(doc):
        parts = original(doc)
        if plan.is_two_sided(doc.meta.order):
            parts.update(plan._hash_parts(plan._executor_values(doc.meta.order)))
        return parts

    mp.setattr(plan, "understanding_parts", with_executor_items, raising=True)


def _beside_record_dropped(mp):
    """order-submit stores no method idea and no condition on the means."""
    from agentctl import cli_order

    original = cli_order.beside_records

    def without_ideas_and_means(doc):
        return {**original(doc), "method_ideas": [], "means_conditions": []}

    mp.setattr(cli_order, "beside_records", without_ideas_and_means, raising=True)


def _beside_in_digest(mp):
    """The agreed digest also covers the records beside the order."""
    import hashlib

    from agentctl import plan

    original = plan.understanding_parts

    def with_beside(doc):
        parts = original(doc)
        order = doc.meta.order
        for b in order.binding_conditions if order is not None else ():
            parts[f"B:{b.id}"] = hashlib.sha256(repr((b.id, b.text)).encode("utf-8")).hexdigest()
        for m in order.method_ideas if order is not None else ():
            parts[f"M:{m.id}"] = hashlib.sha256(repr((m.id, m.text, m.verdict)).encode("utf-8")).hexdigest()
        return parts

    mp.setattr(plan, "understanding_parts", with_beside, raising=True)


def _executor_revision_unguarded(mp):
    """order-executor-revise accepts a revision that moves what the user agreed."""
    mp.setattr("agentctl.cli_order._agreed_parts_moved", lambda doc, agreement: [], raising=True)


def _order_criterion_type_not_adopted(mp):
    """order-agree stops copying the agreed customer side's criterion type into the session."""
    mp.setattr("agentctl.cli_order._adopt_order_criterion_type", lambda state, doc: None, raising=True)


def _order_review_type_from_session(mp):
    """The order review judges the order under the session's criterion type, not the draft's."""
    mp.setattr("agentctl.cli_review._order_review_criterion_type",
               lambda state, doc: state.overall_criterion_type, raising=True)


def _binding_conditions_judged(mp):
    """The binding-condition record and the `binding_conditions` question kind reach the method-statement judge."""
    mp.setattr("agentctl.method_statement.binding_exempt", lambda: False, raising=True)


def _size_predicate_hardcoded(mp):
    """The size line a stage is judged against is a constant in the predicate, not classify's."""
    from agentctl import classify

    def hardcoded(declared_size, size_flags, expected_minutes, thr):
        return (declared_size or 0) > 200 or (expected_minutes or 0) >= 30 or bool(size_flags)

    mp.setattr(classify, "above_threshold", hardcoded, raising=True)


def _stage_order_checks_unchecked(mp):
    """The submission seam stops grading stage descriptions and the sub-plan record a plan carries."""
    mp.setattr("agentctl.submission._stage_order_violations", lambda doc, ctx=None: [], raising=True)


def _stage_description_rule_unwired(mp):
    """No stage description reaches the method-statement judge, so no description is ever read."""
    mp.setattr("agentctl.method_statement.description_statements", lambda doc, stage_index: [],
               raising=True)


def _decided_later_dispatched(mp):
    """A decided-later stage starts without the user's approval of its sub-plan."""
    mp.setattr("agentctl.gates.decided_later_dispatch_blockers",
               lambda state, stage, record, *, subplan_only=False: [], raising=True)


def _parent_resource_dispatched(mp):
    """A stage above the size line starts without the parent's approval of its resources."""
    mp.setattr("agentctl.gates.parent_resource_dispatch_blockers",
               lambda state, stage, record, *, subplan_only=False: [], raising=True)


def _stage_budget_tier_only(mp):
    """A stage's budget is its tier price whatever estimate the parent agreed."""
    from agentctl import effort
    real = effort.stage_budget
    mp.setattr("agentctl.effort.stage_budget",
               lambda tier, thr, agreed=None: real(tier, thr), raising=True)


def _user_line_on_corrected_estimate(mp):
    """The user line is measured against the corrected estimate, not the figure the user approved."""
    from agentctl import sub_plan
    mp.setattr("agentctl.sub_plan.user_figure",
               lambda state, stage_index: sub_plan.agreed_figure(state, stage_index), raising=True)


def _method_review_unbound(mp):
    """A passing method review counts whatever record it was given for."""
    from agentctl import sub_plan

    def recorded(record):
        return record is not None and any(
            r.get("kind") == sub_plan.METHOD_REVIEW_KIND and r.get("verdict") in ("pass", "override")
            for r in record.reviews)
    mp.setattr("agentctl.sub_plan.method_review_recorded", recorded, raising=True)


def _composition_writes_method_review(mp):
    """The composition of pair reviews into a whole-plan pass stamps a method review, though no
    pair shows the method."""
    import time
    from agentctl import cli, cli_review, sub_plan
    from agentctl.plan import load_plan_with_digest
    real = cli_review.cmd_plan_review_compose

    def compose(args, *, store, runner=None):
        directive = real(args, store=store, runner=runner)
        if directive.ok:
            state = cli_review._require(store, args.session)
            doc, _, live = load_plan_with_digest(cli_review._walk_target(args, state))
            sub_plan.record_method_review(
                state, store, doc, verdict="pass",
                reviewer=cli_review.TOPOLOGICAL_COMPOSITION_REVIEWER, plan_sha256=live,
                at=time.time())
            store.save(state)
        return directive
    mp.setattr("agentctl.cli_review.cmd_plan_review_compose", compose, raising=True)
    mp.setitem(cli.COMMANDS, "plan-review-compose", compose)


def _non_customer_approves_as_user(mp):
    """`approve` carries the user's authority for any approver but the agent."""
    from agentctl import cli_approval
    real = cli_approval._write_stage_approvals
    mp.setattr("agentctl.cli_approval._write_stage_approvals",
               lambda state, store, *, by_agent, by_user=None: real(state, store, by_agent=by_agent),
               raising=True)


def _first_figure_refusal_one_text(mp):
    """A first figure refused for a changed estimate always names the same way on."""
    mp.setattr("agentctl.cli_approval._estimate_changed_text",
               lambda state, stage, act: "the estimate changed", raising=True)


def _met_in_dropped(mp):
    """The phase a difficulty was met in is lost at every seam: the leaf frontmatter never
    carries it, a search for a phase no longer filters or ranks by it, and a record's
    `met_in` loads as None."""
    mp.setattr("lib.difficulty_phase.format_met_in", lambda phases: "", raising=True)
    mp.setattr("lib.difficulty_phase.matches", lambda value, wanted: True, raising=True)
    mp.setattr("lib.difficulty_phase.names_phase", lambda value, wanted: False, raising=True)
    mp.setattr("lib.difficulty_phase.phase_of", lambda value: None, raising=True)


def _understanding_budget_never_repriced(mp):
    """Understanding an order stays priced at the configured default whatever its type record
    estimates, and the pricing type is never recorded."""
    from agentctl import understanding_pricing

    mp.setattr(understanding_pricing, "price",
               lambda default, entry, path: understanding_pricing._default(default, None, "never re-priced"),
               raising=True)


def _actual_not_written_back(mp):
    """The understanding actual is never written to the pricing type's record at resolve."""
    from agentctl import understanding_pricing

    mp.setattr(understanding_pricing, "write_back",
               lambda armings, *, session, runner=None: {"written": [], "skipped": "mutant", "retry": None,
                                                         "already_there": False, "replaced_confirmed": None},
               raising=True)


def _overrun_reported_only(mp):
    """An effort fire is raised and refuses the act, but takes the session into no difficulty: the
    node stays where the act found it and no record is opened."""
    from agentctl import cli_common, cli_order

    mp.setattr(cli_common, "_enter_effort_diagnosis", lambda state: None, raising=True)
    mp.setattr(cli_order, "_enter_effort_diagnosis", lambda state: None, raising=True)


def _understanding_fire_unrouted(mp):
    """A fire on understanding the order (the node ROUTED) is refused but takes no route into a
    difficulty, while planning and stage fires still do."""
    from agentctl import cli_common, cli_order
    from agentctl.state import Node

    real = cli_common._enter_effort_diagnosis

    def enter(state):
        return None if state.node == Node.ROUTED.value else real(state)

    mp.setattr(cli_common, "_enter_effort_diagnosis", enter, raising=True)
    mp.setattr(cli_order, "_enter_effort_diagnosis", enter, raising=True)


def _agent_acknowledges_user_line(mp):
    """Every fire is the agent's to acknowledge, whichever line it was raised at."""
    from agentctl import effort_segments

    mp.setattr(effort_segments, "line_acknowledged_by",
               lambda fire: effort_segments.AUTHORITY_AGENT, raising=True)


def _disclosure_omits_phases(mp):
    """The effort disclosure, and with it the closing report, lists no understanding or planning segment."""
    from agentctl import effort_segments
    real = effort_segments.timeline
    phases = (effort_segments.UNDERSTANDING, effort_segments.PLANNING)
    mp.setattr("agentctl.effort_segments.timeline",
               lambda ledger, *a, **kw: [e for e in real(ledger, *a, **kw) if e["segment"] not in phases],
               raising=True)


def _small_task_gets_phase_segments(mp):
    """A chat or small-change session's planning line carries the author and work item of a phase."""
    mp.setattr("agentctl.cli_common._phase_free", lambda state: False, raising=True)


def _product_replan_unrouted(mp):
    """Every replan is classified as a method change (class (c)), whatever its diff touches: a
    changed root product, executor side or stage description is routed as one the executor decides,
    so the routing refuses nothing and the in-boundary route re-stamps."""
    from agentctl import gates

    mp.setattr("agentctl.gates.classify_replan",
               lambda old, new, change=None: gates.ReplanClasses(method=("every diff",)),
               raising=True)


OLD_FORM_MARK_TARGETS = ("agentctl.gates.is_two_sided", "agentctl.cli_approval.is_two_sided")


def _old_form_mark_ignored(mp):
    """Every order reads as two-sided: an old-form order is routed by the new form's classes.

    One plant over a LIST of targets: each place that reads the old-form mark is patched
    here, so a later stage adds its target to the tuple and not a second mutant."""
    for target in OLD_FORM_MARK_TARGETS:
        mp.setattr(target, lambda order: True, raising=True)


def _any_setter_decision_unblocks(mp):
    """An objection reads as lifted when a lifting decision exists for the same CONDITION, whichever
    objection it answers: the decision on an earlier objection lifts a later one to that condition."""
    from agentctl import gates

    mp.setattr("agentctl.gates.objection_lifted",
               lambda objection, decisions: any(
                   d.condition == objection.get("condition") and d.value in gates.LIFTING_VALUES
                   for d in gates._decision_rows(decisions)),
               raising=True)


def _brief_order_part_unchecked(mp):
    """A brief above the size line is never found to lack an order part."""
    mp.setattr("agentctl.brief_order.order_part_violations", lambda parts: [], raising=True)


def _dispatch_size_unpassed(mp):
    """The executed stage's declared size and signs, and the class of the session a spawn
    serves, are ignored: only the spawn's explicit inputs decide its size."""
    from agentctl import brief_order, classify

    def explicit_only(*, stage, declared_size, size_flags, thr, session_above=None):
        explicit = brief_order.explicit_declared(declared_size, size_flags)
        raised = explicit and classify.above_threshold(declared_size, tuple(size_flags or ()), None, thr)
        return brief_order.SizeVerdict(raised, "explicit" if explicit else "undeclared")

    mp.setattr("agentctl.brief_order.resolve_size", explicit_only, raising=True)


def _reconstruction_unrecorded(mp):
    """A linked child's method is accepted with no reconstruction of the handed order recorded
    and none confirmed by the session that ordered the stage."""
    mp.setattr("agentctl.cli_plan._method_before_reconstruction_blockers",
               lambda state, doc, store, **_kw: [], raising=True)


def _approved_subplan_child_replans(mp):
    """A child handed the user's approved sub-plan ignores it: no start is decided from the
    block, so the child plans again and its brief tells it to plan."""
    mp.setattr("agentctl.norm_handoff.child_starts_approved",
               lambda handoff, prior=None: False, raising=True)


def _child_link_off(mp):
    """The child-contour kill switch answers off: every spawn and dispatch of a plan stage goes
    out unlinked, as it did while the switch row shipped off."""
    mp.setattr("agentctl.config.child_contour_linking_enabled", lambda *a, **k: False, raising=True)


def _child_start_counts_unrecorded(mp):
    """The child's execution entry is never found in its history, so a dispatch's run records
    no entry and its counts are not cut at one (they take the whole history)."""
    mp.setattr("agentctl.child_start.entry_position", lambda history: None, raising=True)


MUTANTS = {
    "approved_subplan_child_replans": _approved_subplan_child_replans,
    "any_setter_decision_unblocks": _any_setter_decision_unblocks,
    "product_replan_unrouted": _product_replan_unrouted,
    "old_form_mark_ignored": _old_form_mark_ignored,
    "disclosure_omits_phases": _disclosure_omits_phases,
    "small_task_gets_phase_segments": _small_task_gets_phase_segments,
    "overrun_reported_only": _overrun_reported_only,
    "understanding_fire_unrouted": _understanding_fire_unrouted,
    "agent_acknowledges_user_line": _agent_acknowledges_user_line,
    "understanding_budget_never_repriced": _understanding_budget_never_repriced,
    "actual_not_written_back": _actual_not_written_back,
    "met_in_dropped": _met_in_dropped,
    "method_review_unbound": _method_review_unbound,
    "composition_writes_method_review": _composition_writes_method_review,
    "non_customer_approves_as_user": _non_customer_approves_as_user,
    "first_figure_refusal_one_text": _first_figure_refusal_one_text,
    "stage_budget_tier_only": _stage_budget_tier_only,
    "user_line_on_corrected_estimate": _user_line_on_corrected_estimate,
    "decided_later_dispatched": _decided_later_dispatched,
    "parent_resource_dispatched": _parent_resource_dispatched,
    "size_predicate_hardcoded": _size_predicate_hardcoded,
    "stage_order_checks_unchecked": _stage_order_checks_unchecked,
    "stage_description_rule_unwired": _stage_description_rule_unwired,
    "binding_conditions_judged": _binding_conditions_judged,
    "order_criterion_type_not_adopted": _order_criterion_type_not_adopted,
    "order_review_type_from_session": _order_review_type_from_session,
    "no_search_record": _no_search_record,
    "correction_unrecorded": _correction_unrecorded,
    "binding_decision_unrecorded": _binding_decision_unrecorded,
    "old_form_estimate_unhashed": _old_form_estimate_unhashed,
    "executor_side_digested": _executor_side_digested,
    "new_parts_always_digested": _new_parts_always_digested,
    "executor_parts_in_understanding": _executor_parts_in_understanding,
    "beside_record_dropped": _beside_record_dropped,
    "beside_in_digest": _beside_in_digest,
    "executor_revision_unguarded": _executor_revision_unguarded,
    "draft_coverage_rendered": _draft_coverage_rendered,
    "exemption_report_unchecked": _exemption_report_unchecked,
    "exemption_asks_children": _exemption_asks_children,
    "exemption_over_asks": _exemption_over_asks,
    "challenge_token_marker_blind": _challenge_token_marker_blind,
    "challenge_after_downgrade": _challenge_after_downgrade,
    "agreed_forwarded_on_draft": _agreed_forwarded_on_draft,
    "digest_proposal_partial": _digest_proposal_partial,
    "seam_unwired": _seam_unwired,
    "pair_proposal_clause_omitted": _pair_proposal_clause_omitted,
    "adopted_proposal_unfiltered": _adopted_proposal_unfiltered,
    "rejected_proposal_filtered": _rejected_proposal_filtered,
    "unit_base_omits_proposals": _unit_base_omits_proposals,
    "draft_walk_empty": _draft_walk_empty,
    "agreed_label_unconditional": _agreed_label_unconditional,
    "agreed_digest_not_forwarded": _agreed_digest_not_forwarded,
    "pair_digest_not_forwarded": _pair_digest_not_forwarded,
    "driver_agreement_unread": _driver_agreement_unread,
    "spawner_digest_dropped": _spawner_digest_dropped,
    "spawner_refuses_draft": _spawner_refuses_draft,
    "draft_recorded_as_topo": _draft_recorded_as_topo,
    "agree_without_ask": _agree_without_ask,
    "divergence_ignored": _divergence_ignored,
    "challenge_not_recorded": _challenge_not_recorded,
    "understanding_routes_order_token": _understanding_routes_order_token,
    "reraise_unmatched": _reraise_unmatched,
    "explicit_host_arms": _explicit_host_arms,
    "depth_flag_exempts": _depth_flag_exempts,
    "headless_channel_ignored": _headless_channel_ignored,
    "verdict_unchecked": _verdict_unchecked,
    "digest_ignores_constraints": _digest_ignores_constraints,
    "completeness_unchecked": _completeness_unchecked,
    "place_contributes_when_empty": _place_contributes_when_empty,
    "order_review_unbound": _order_review_unbound,
    "order_anchor_unchecked": _order_anchor_unchecked,
    "order_receipt_unbound": _order_receipt_unbound,
    "order_stale_draft_presented": _order_stale_draft_presented,
    "brief_order_part_unchecked": _brief_order_part_unchecked,
    "dispatch_size_unpassed": _dispatch_size_unpassed,
    "reconstruction_unrecorded": _reconstruction_unrecorded,
    "child_link_off": _child_link_off,
    "child_start_counts_unrecorded": _child_start_counts_unrecorded,
}


def active_mutant() -> str | None:
    """The mutant named in the environment, or None when none is requested."""
    return os.environ.get(ENV) or None


def apply_active_mutant(monkeypatch) -> str | None:
    """Plant the requested mutant through `monkeypatch`; None when none is requested.
    Fails closed (exit 4) on a name outside MUTANTS or a target that does not exist."""
    name = active_mutant()
    if name is None:
        return None
    if name not in MUTANTS:
        _usage_error(f"{ENV}={name!r} is not a known mutant; known: {sorted(MUTANTS)}")
    try:
        MUTANTS[name](monkeypatch)
    except (AttributeError, ImportError) as exc:
        _usage_error(f"mutant {name!r} has no target to patch: {exc}")
    return name


@pytest.fixture(autouse=True)
def mutant(monkeypatch):
    """The stage contract's fixture: `from order_agreement_mutants import mutant` in a
    test module plants the requested mutant for every test in it."""
    return apply_active_mutant(monkeypatch)


def _usage_error(message: str):
    """End the process with USAGE_ERROR. `pytest.exit` is not used: raised from a fixture
    it crashes pytest's own warnings plugin in sessionfinish and the run ends with exit 1,
    the code that means 'a test caught the mutant'; raised at import it is a collection
    error, exit 2. Neither may be mistaken for a kill."""
    sys.stderr.write(f"order_agreement_mutants: {message}\n")
    sys.stderr.flush()
    os._exit(USAGE_ERROR)


BASE_REVIEW_KILLERS = {
    "driver_agreement_unread": "test_driver_run_hands_the_status_digest_to_unit_base_and_every_base_pair",
    "rejected_proposal_filtered": "test_pair_section_lists_a_rejected_proposal_against_any_requirement",
    "unit_base_omits_proposals": "test_unit_base_bundle_inlines_activity_difficulty_place_requirements_proposals_constraints",
    "draft_walk_empty": "test_driver_walks_exactly_unit_base_for_a_draft",
    "agreed_label_unconditional": "test_label_appears_only_when_the_passed_digest_equals_the_plans[unit]",
    "agreed_digest_not_forwarded": "test_driver_forwards_the_agreement_digest_to_the_unit_base_spawn",
    "pair_digest_not_forwarded": "test_driver_forwards_the_agreement_digest_to_every_base_pair_spawn",
    "spawner_digest_dropped":
        "test_spawner_prompt_for_a_draft_unit_base_carries_the_label_for_the_agreed_digest",
    "spawner_refuses_draft": "test_spawner_loads_an_order_draft_and_a_plan",
    "draft_recorded_as_topo": "test_driver_settle_of_a_draft_review_records_it_under_scope_order",
    "draft_coverage_rendered": "test_unit_base_bundle_of_a_draft_says_coverage_does_not_apply",
    "agreed_forwarded_on_draft":
        "test_driver_run_of_a_draft_hands_no_digest_even_when_status_has_an_agreement",
    "pair_proposal_clause_omitted": "test_pair_condition_three_asks_that_no_rejected_proposal_is_realized",
    "adopted_proposal_unfiltered":
        "test_pair_section_lists_the_proposals_of_its_own_edge_only",
}


def rewritten_files():
    """Only the base review family is registered for reuse."""
    return ("scripts/agentctl/render.py", "scripts/plan-review-topological.py", "scripts/spawn-specialist.py")


def named_tests():
    return [f"scripts/tests/test_order_base_review.py::{node}" for node in BASE_REVIEW_KILLERS.values()]
