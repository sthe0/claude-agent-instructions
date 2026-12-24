"""Where the level that set a binding condition keeps its decisions, and which decisions a session
reads. Below the command modules, so a renderer reads the decisions without importing one."""
from __future__ import annotations

from dataclasses import dataclass

from . import sub_plan
from .state import SessionState
from .store import StateStore


def _frame_stage_conditions(frame) -> tuple[dict, ...] | None:
    """The binding conditions the parent plan's stage that `frame` was pushed for states, or
    None when the snapshot has no such stage or it states none."""
    stage = next((s for s in frame.stages if s.index == frame.originating_stage), None)
    if stage is None or not stage.binding_conditions_stated:
        return None
    return tuple(stage.binding_conditions)


def _linked_norm_conditions(parent_link: dict) -> tuple[dict, ...] | None:
    """The binding conditions of the stage a child contour was linked at, read from the norm
    the link carries, or None when the norm states no stage description."""
    description = (parent_link.get("norm") or {}).get("description_place") or ()
    tagged = next((e for e in description if e and e[0] == "description"), None)
    if tagged is None:
        return None
    return tuple({"id": c[0], "text": c[1], "set_by": c[2]} for c in tagged[2])


@dataclass(frozen=True)
class SetterSite:
    """Where the level that set the conditions of a stage keeps its decisions. `owner` is the
    session whose state holds them; `key` is the record in `owner.sub_plan_records` (None for the
    root level, whose decisions sit in `owner.root_conditions`); `above` are the conditions that
    level itself carries from above (None at the root); `depth` is `len(owner.plan_stack)` while
    the setter's own plan is the one running there: a session whose stack is deeper is below the
    setter's level."""
    owner: SessionState
    key: str | None
    above: tuple[dict, ...] | None
    depth: int

    @property
    def is_root(self) -> bool:
        return self.key is None

    def decisions(self) -> list:
        """The decisions the setter level recorded, as `sub_plan.SetterDecision` rows."""
        if self.key is None:
            raw = self.owner.root_conditions.get("decisions") or []
            return [sub_plan.SetterDecision.from_dict(r) for r in raw]
        record = self.owner.sub_plan_records.get(self.key)
        return list(sub_plan.SubPlanRecord.from_dict(record).setter_decisions) if record else []

    def write_decision(self, decision: dict) -> None:
        """Append a decision where the setter level keeps them (the reader of check 13 reads it
        from here)."""
        if self.key is None:
            self.owner.root_conditions.setdefault("decisions", []).append(decision)
        else:
            self.owner.sub_plan_records.setdefault(self.key, {}).setdefault(
                "setter_decisions", []).append(decision)


def _setter_site(state: SessionState, parent_state: SessionState | None) -> SetterSite | None:
    """The level that set the conditions of the stage the plan carrying the sub-plan record
    builds, and where its decisions are kept. That level is the plan above the carrying one: for a
    plan in a frame nested in another frame, the record of the frame below it; for a frame
    directly under a child contour's plan, the record that contour carries; for a child contour's
    own plan, the record its parent session carries (the parent's own contour, or the frame it
    runs in). The root level builds no stage and carries no record: its decisions are
    `root_conditions` of the session that holds the order (the session itself, or the linked
    parent). None when no level above exists, or the parent state was not given."""
    return _setter_site_at(state, parent_state, len(state.plan_stack))


def _origin_site(state: SessionState, store: StateStore | None,
                 parent_state: SessionState | None, condition_id: str) -> SetterSite | None:
    """The level that set the condition `condition_id` the plan carrying the sub-plan record of
    `state` is bound by: the setter level of that plan, or, when that level carries the condition
    from above, the level above it, and so on up to the root (the user). A condition keeps its
    original setter however far down it was inherited. Stops at the nearest level whose own
    carried conditions are unknown, or above which no level can be read."""
    site = _setter_site(state, parent_state)
    while (site is not None and not site.is_root and site.above is not None
           and condition_id in {c["id"] for c in site.above}):
        owner = site.owner
        parent = None
        if site.depth == 0 and owner.parent_link and store is not None:
            parent = store.load(owner.parent_link["parent_session"])
        above = _setter_site_at(owner, parent, site.depth)
        if above is None:
            break
        site = above
    return site


def _inherited_decisions(state: SessionState) -> list:
    """The decisions the carrying records of this session hold that answer an objection this
    session raised against a condition it inherits (`condition-decide` writes them there when the
    level that set the condition is above the nearest one): `sub_plan.SetterDecision` rows."""
    mine = {o["id"] for o in sub_plan.session_objections(state) if o.get("inherited_into")}
    return [sub_plan.SetterDecision.from_dict(d) for raw in state.sub_plan_records.values()
            for d in raw.get("setter_decisions") or [] if d.get("objection") in mine]


def _setter_site_at(state: SessionState, parent_state: SessionState | None,
                    depth: int) -> SetterSite | None:
    """`_setter_site` for the plan of `state` that runs when its plan stack is `depth` deep."""
    if depth >= 2:
        frame = state.plan_stack[depth - 2]
        return SetterSite(state, sub_plan.record_key(frame.originating_stage, depth - 2),
                          _frame_stage_conditions(frame), depth - 1)
    if depth == 1:
        if state.parent_link:
            link = state.parent_link
            return SetterSite(state, sub_plan.record_key(link.get("stage_index")),
                              _linked_norm_conditions(link), 0)
        return SetterSite(state, None, None, 0)
    if parent_state is not None:
        if parent_state.plan_stack:
            frames = len(parent_state.plan_stack)
            frame = parent_state.plan_stack[-1]
            return SetterSite(parent_state, sub_plan.record_key(frame.originating_stage, frames - 1),
                              _frame_stage_conditions(frame), frames)
        if parent_state.parent_link:
            link = parent_state.parent_link
            return SetterSite(parent_state, sub_plan.record_key(link.get("stage_index")),
                              _linked_norm_conditions(link), 0)
        return SetterSite(parent_state, None, None, 0)
    return None


def _parent_state_of(state: SessionState, store: StateStore | None) -> SessionState | None:
    """The linked parent's state for a session with no frame open, the only case that reads the
    setter level from the parent session (`_stage_order_context` loads it the same way)."""
    if state.plan_stack or not state.parent_link or store is None:
        return None
    return store.load(state.parent_link["parent_session"])


def _origin_decisions(state: SessionState, store: StateStore | None,
                      parent_state: SessionState | None, conditions) -> list:
    """The decisions the level that set each condition of `conditions` recorded on it, for the
    conditions the nearest setter level carries from above: read from that original setter's own
    list (`_origin_site`), where `condition-decide` writes them whichever session below raised the
    objection. This is what makes every session bound by the condition resolve one text and one
    version, not only the session that raised the objection. Nothing without a store."""
    nearest = _setter_site(state, parent_state)
    if store is None or nearest is None or nearest.is_root or not nearest.above:
        return []
    carried = {c["id"] for c in nearest.above}
    found = []
    for condition in conditions or ():
        cid = condition["id"]
        if cid not in carried:
            continue
        origin = _origin_site(state, store, parent_state, cid)
        if origin is None:
            continue
        if not origin.is_root and (origin.above is None or cid in {c["id"] for c in origin.above}):
            continue
        found += [d for d in origin.decisions() if d.condition == cid]
    return found


def visible_condition_decisions(state: SessionState, store: StateStore | None) -> list:
    """Every decision on a binding condition that `state` reads, as `sub_plan.SetterDecision`
    rows: those of the root level it holds (`root_conditions`), of the level above the plan it
    carries, of the original setter of a condition that level carries from above, and those
    written into its own carrying records. The one list a rendering of the plan's conditions
    resolves their text and version from (`gates.current_condition_text` picks the match by id)."""
    parent_state = _parent_state_of(state, store)
    conditions = None
    if state.plan_stack:
        conditions = _frame_stage_conditions(state.plan_stack[-1])
    elif state.parent_link:
        conditions = _linked_norm_conditions(state.parent_link)
    site = _setter_site(state, parent_state)
    return [*(sub_plan.SetterDecision.from_dict(d)
              for d in state.root_conditions.get("decisions") or []),
            *(site.decisions() if site is not None else []),
            *_origin_decisions(state, store, parent_state, conditions),
            *_inherited_decisions(state)]


def condition_decisions_of_session(session_id: str | None, store: StateStore | None) -> list:
    """`visible_condition_decisions` of the session `session_id`; nothing without a session, a
    store or a state on record (a rendering is then the plan file as written). A state that is
    on record but does not read raises: a rendering must not silently drop a decision."""
    if not session_id or store is None:
        return []
    state = store.load(session_id)
    return visible_condition_decisions(state, store) if state is not None else []
