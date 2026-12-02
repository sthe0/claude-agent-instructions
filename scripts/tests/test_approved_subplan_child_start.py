"""A child handed a stage whose sub-plan the user approved starts executing it.

The handoff of a work dispatch carries an `approved_subplan` block -- the id of the sub-plan the
user approved plus the reconstruction and confirmation records of the planning-time agreement --
and a child that reads it enters EXECUTING of its stage with no order agreement, submission or
review of a plan of its own (`cli_common._adopt_norm_handoff`). A handoff without the block starts
as it always did. Departures from the started stage are judged against the stage's order: inside
it the child self-approves; leaving it, or needing more than the approved resources, goes to the
parent; breaking a binding condition is refused until its setter has decided.

Fixtures are real: sessions in a `FileStateStore`, handoffs written by `norm_handoff` and a spawn
driven up to the launch by `spawn-specialist.py main`. Nothing here reaches a model or a judge.
"""
from __future__ import annotations

import json

import pytest

from agentctl import norm_handoff, sub_plan
from agentctl import state as state_mod
from test_norm_handoff import (
    HANDOFF_ENV, SPAWN, _executing, _read_exported, _record, _spawn, _write_handoff,
)

RECONSTRUCTION = "the order is to split the module so each part loads alone; the check proves it"
PARENT = "asp-parent"
CHILD_HOLDER = "asp-holder"


def _sub_plan_record(stage: int = 1, method: str = "split the module") -> sub_plan.SubPlanRecord:
    record = sub_plan.SubPlanRecord(
        stage=stage, means="Edit", method=method, procedure="1. read 2. edit", conditions="- c",
        estimate=sub_plan.Estimate(minutes=30, usd=1.0, author="executor", confirmer="executor",
                                   basis="sized by the test"),
        resource_request=[{"stage": stage, "allow": ["Edit"], "add_dirs": []}])
    record.reviews = [{"kind": sub_plan.METHOD_REVIEW_KIND, "verdict": "pass", "by": "reviewer",
                       "bound_to": sub_plan.approval_digest(record)}]
    return record


def hold_subplan(store, parent_id: str = PARENT, *, user_approved: bool = True,
                 confirmed: bool = True, reconstructed: bool = True, planning: bool = False,
                 reviewed: bool = True, method: str = "split the module") -> sub_plan.SubPlanRecord:
    """Give the parent session `parent_id` stage 1's sub-plan the way a planning dispatch leaves
    it: the record, the reconstruction `plan --reconstruction` wrote and the confirmation
    `approve-stage-resources --confirm-reconstruction` wrote sit in the planning child's state and
    the parent's approvals; the user's approval is the parent's, written by `approve-subplan`."""
    record = _sub_plan_record(method=method)
    if not reviewed:
        record.reviews = []
    holder = state_mod.SessionState(
        session_id=CHILD_HOLDER, task_id="t",
        parent_link={"parent_session": parent_id, "stage_index": 1,
                     "created_at": "2026-01-01T00:00:00+00:00"})
    sub_plan.store(holder, record)
    if reconstructed:
        sub_plan.write_reconstruction(holder, 1, RECONSTRUCTION)
    store.save(holder)
    parent = store.load(parent_id)
    if confirmed:
        sub_plan.write_reconstruction_confirmation(parent, 1, parent_id, RECONSTRUCTION)
    if user_approved:
        sub_plan.write_user_approval(parent, 1, record)
    if planning:
        sub_plan.set_planning_mark(parent, 1, True)
    store.save(parent)
    return record


def spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch, parent_id: str = PARENT) -> dict:
    """The handoff record a work dispatch of stage 1 of `parent_id` exports."""
    rc, env = _spawn(monkeypatch, tmp_path, venued_fixtures_dir, parent_id, stage_index=1,
                     kind="developer")
    assert env is not None, f"setup: the spawn did not reach the launch (rc={rc})"
    return _read_exported(env[HANDOFF_ENV])[3]


@pytest.fixture
def parent(store, venued_fixtures_dir):
    _executing(store, PARENT, venued_fixtures_dir)
    return PARENT


class TestHandoff:
    """Step 1: what the record carries, and when."""

    def test_an_approved_confirmed_subplan_is_carried_with_its_records(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        record = hold_subplan(store)
        carried = spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch)["approved_subplan"]
        assert carried == {
            "id": sub_plan.approval_digest(record), "reconstruction": RECONSTRUCTION,
            "confirmation": {"confirmer": PARENT,
                             "reconstruction_sha256": sub_plan.reconstruction_digest(RECONSTRUCTION)}}

    def test_a_reviewed_and_confirmed_subplan_without_the_users_approval_carries_no_block(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store, user_approved=False, reviewed=True, confirmed=True)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_an_approval_of_another_sub_plan_carries_no_block(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        """The user approved the sub-plan as it stood; the record since changed (a new id)."""
        record = hold_subplan(store)
        holder = store.load(CHILD_HOLDER)
        sub_plan.store(holder, _sub_plan_record(method="a different method"))
        holder.sub_plan_records[sub_plan.record_key(1)]["reviews"] = []
        store.save(holder)
        assert sub_plan.approval_digest(sub_plan.read(store.load(PARENT), 1, store)) \
            != sub_plan.approval_digest(record)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    @pytest.mark.parametrize("missing", ["confirmed", "reconstructed"])
    def test_an_unconfirmed_reconstruction_carries_no_block(
            self, missing, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store, **{missing: False})
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_a_planning_dispatch_carries_no_block(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store, planning=True)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_a_stage_with_no_subplan_hands_the_record_it_always_did(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        record = spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch)
        assert "approved_subplan" not in record

    def test_unreadable_parent_records_never_refuse_the_spawn(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        """The spawn-time read of the parent's records: a failing read hands no block and the
        spawn still launches."""
        hold_subplan(store)

        def broken(*_a, **_k):
            raise OSError("state unreadable")

        monkeypatch.setattr(sub_plan, "read", broken)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_the_handed_block_reaches_the_link_the_child_adopts(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store)
        record = spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch)
        value = _write_handoff(store, record, "asp-adopter")
        link, why = norm_handoff.verify_env_value(value)
        assert why is None and link["approved_subplan"] == record["approved_subplan"]

    @pytest.mark.parametrize("damage", [
        lambda b: b.pop("id"), lambda b: b.update(reconstruction=""),
        lambda b: b["confirmation"].pop("confirmer"),
        lambda b: b.update(confirmation="yes"), lambda b: b.clear()])
    def test_a_half_written_block_is_not_adopted(self, damage, store, venued_fixtures_dir):
        record = _record(venued_fixtures_dir)
        block = {"id": "a" * 64, "reconstruction": RECONSTRUCTION,
                 "confirmation": {"confirmer": "p", "reconstruction_sha256": "b" * 64}}
        damage(block)
        record["approved_subplan"] = block
        link, why = norm_handoff.verify_env_value(_write_handoff(store, record, "asp-half"))
        assert why is None and "approved_subplan" not in link

    def test_a_handoff_without_the_block_adopts_a_link_without_the_key(
            self, store, venued_fixtures_dir):
        link, why = norm_handoff.verify_env_value(
            _write_handoff(store, _record(venued_fixtures_dir), "asp-plain"))
        assert why is None and "approved_subplan" not in link
        assert json.dumps(link)  # the link stays serializable state
