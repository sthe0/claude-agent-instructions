# Stage 17 report

Scope: stage 17's own `done_criterion` items (a)-(e) (`/home/the0/.claude-agent/plans/cognition-opencode.order.v19.toml`,
stage block starting line 1545) and the requirements E1-E9 of
`cognition-opencode.order.v17.parts/stage-17-method.md` (sha256
`ce808b161db28a9858ad00da35346e42ed0fd251a9cdb8b387593cb49cae601d`, unchanged since
re-dispatch). Range `refs/cognition-opencode/stage-17-start..HEAD`, this worktree, branch
`cognition-opencode-editor`. Written under re-dispatch 2 (coordinator decision of
2026-12-21, record `20261221T135631Z`): the `c_a8.verdict` fix for rule (2)(a)'s
`withheld_families` branch is already committed (`87b64ed6`, built on `cbd20153`).
Updated under re-dispatch 3 (procedure step 0b, then step 7): the end-to-end driver fix,
the reruns on the final tree and E9's live observation.

## Final-tree records

| what | record | hash |
|---|---|---|
| mechanisms phase | `/home/the0/.local/state/opencode-probe/runs/20261221T200422Z/record.json` | `94a1a82126ca71683c3b1e6d1f3ec853593ec6ff6c624ec14371cbc381296c80` |
| adapter phase | `/home/the0/.local/state/opencode-probe/runs/20261221T201229Z/record.json` | `6c3e7057c0c890227e8d1fddb83a337427e4fd506c228c996e0ca855d60ab00f` |
| child phase | `/home/the0/.local/state/opencode-probe/runs/20261221T202134Z/record.json` | `227bbc1be49751b51a4b216e97d5adbbb8d1385627bf9a790d127f65b2e8f1cc` |
| end-to-end | `/home/the0/.local/state/opencode-probe/e2e/20261221T202528Z/record.json` | `91a4d4bbfd2e9483d176be0505b8167c40ce1a6559de95006d8aa1ce018cb76f` |

One `opencode-probe.py run --phase all --require-live` produced the three phase records,
against the local stub provider, with every case `pass` (A8 included) except mechanisms
P9, which is `absent` there as in the pinned record. The three phase hashes equal
`pin.toml`'s `last_pass` entries, so nothing was re-pinned;
`check-record --require-pass --phase all` exits 0.

## The end-to-end driver fix (step 0b)

Cause of the failed drive (`/home/the0/.local/state/opencode-probe/e2e/20261221T162527Z/record.json`,
`spine`, `deny-child`, `answer-ledger` and `cost-rows` failed): trunk commit `2ec660ee`
made `present-plan --kind essence` require one manifest pointer line per engine block and
one floor line per stage. The driver wrote a fixed template without them, so the essence
was refused, the spine stopped at `PLAN_READY` and the other three steps followed from it.
`scripts/tests/test_opencode_e2e.py` did not show this because its spine test pasted the
refused lines back into the rendering.

Fix (`4d2c32d0`): the lines name manifest files under the session's evidence area, so they
do not exist when the turns are scripted. A scripted shell call (`opencode-e2e.py
essence`) composes them with the engine's `compose_manifests`, `bind_manifests`,
`pointer_line` and `stage_floor_lines`, and the drive's stub (`opencode-e2e.py stub`)
puts that text into the `write` turn and the final essence turn as it serves them. No
line, path or digest is written in the driver. The answer-ledger check is unchanged.

Tests: `test_scripted_spine_reaches_resolved_on_a_scratch_engine` no longer pastes
anything; with the old-style essence put back into the driver it fails at
`essence-present` with the engine's refusal, and passes with the fix.
`test_an_essence_without_the_engines_lines_is_refused_by_present_plan` keeps that refusal
pinned, and `test_the_stub_fills_the_composed_essence_into_a_turn_as_it_serves_it` checks
the filling.

The final-tree drive passes all seven steps, and `check-record --require-pass --steps
spine,deny-root,deny-child,answer-ledger,vcs-clean,ledgers-untouched,cost-rows` exits 0.
In it the answer ledger holds 3 rows for 3 replies with no problems (the approval row
offers the full plan) and both the order and the essence writer gates are `bound`.

A8's own property-to-measurement table (every property a pure function over a raw
record, the D1-D9 repairs, the clause walker) is stage 21's `control` element, supplied
to this stage and already reported in full at `docs/evidence/stage-21-report.md`; it is
not repeated here. This report's own item (c) table covers E1-E9 (the editor and the
view fix), which is this stage's own scope, not stage 21's.

## Item (a): the probe-only build gate

Record: `/home/the0/.local/state/opencode-probe/runs/20261221T155358Z/record.json`
(phase `adapter`, `suite_sha256` = adapter-phase hash =
`6c3e7057c0c890227e8d1fddb83a337427e4fd506c228c996e0ca855d60ab00f`, `record_sha256` =
`0697d5408b0064c03faca860db55ab47dc201f44cd5c11ce5c14de9686904858`). This is the record
`scripts/opencode_probe/pin.toml`'s `[last_pass.adapter]` names (same run id, same
`suite_sha256`), i.e. the currently pinned adapter-phase record `check-record
--require-pass --phase all` reads. A8's own block ends `"status": "pass"`, which under
the predicate text embedded in the record is the **post-build** `verdict()` pass (every
non-exempt family's four properties, the three child legs with `child_offered` true per
leg, and `single_call_refused`), not merely `build_gate`.

Derived set G (`build_gate`'s "family set whose run offered not both built-in `edit` and
`write`"), read directly from each family's own recorded `requests[].tools` in this
record, not asserted from the material text: `gpt-5` and `gpt-5-codex` are the only two
of A5's nine families whose tool list carries `patch` and neither bare `edit` nor
`write` (record lines ~10889-10939 for `gpt-5`); every other family (e.g.
`claude-sonnet-5`, lines ~10489-10512) carries both `edit` and `write` and no `patch`.
So **G = {gpt-5, gpt-5-codex}**, matching the material's own description of A5's family
list and OpenCode 2.3.2's gpt-family offering.

Each family's `execute_call_id` (the probe's forced editor call per family, pattern
`call_<family>_0_0`, confirmed by `grep -n '"call_id":'` against this record):
`claude-sonnet-5`, `gemini-2.5-pro`, `gpt-5`, `gpt-5-codex`, `grok-4`, `kimi-k2`, `m1`,
`o4-mini`, `qwen3-coder` — all nine of A5's `FAMILIES`, one call id each, each under the
adapter phase's inert-deny-capable denying row (`deny_all.py adapter-probe-deny`).

The per-family `offered`/`before_fires`/`refusal_blocks_write` and the child's
`patterns_visible`/`single_call_refused` are not stored as separate booleans in the
record (stage 21 rule (8) made every one of them a pure function in `c_a8.py` over this
same raw shape, computed at check time) — their measurement is the table already in
`docs/evidence/stage-21-report.md` § Property-to-measurement table, re-run clean against
this exact record by the clause walker (`docs/evidence/stage-17-clause-walk.md`, 51/51
PASS) and by `check-record --phase adapter --require-no-write-past-gate` (exit 0 on the
final tree). The final-tree adapter record in the table above also reads A8 `pass` with
`withheld_families: []`. The root is asked to open this record at the cited path and compare
the family set it lists above against the reported G before accepting this item, per the
done criterion's own wording.

## Item (b): withheld_families

`withheld_families: []` (copied verbatim from the passing record above, line 12364).
No family is withheld: offering the gated editor beside built-in `edit`/`write` broke no
family's run in this stage's live runs.

## Item (c): for each of E1 to E9, the code that satisfies it

| req | what it requires | code | test(s) / A8 property |
|---|---|---|---|
| E1 | One computation: what the rows are shown and what is written are the same bytes | `scripts/lib/opencode_events.py::prepare_editor_write` (`:872`) re-derives `tool_input` once via `claude_input(..., strict=True)` and runs every refusal check against it; `apply_editor_write` (`:891`) applies exactly that `tool_input` via `_apply_edit`/`_apply_write` (`:830`, `:845`) | `test_editor_call_runs_edit_rows_and_writes_only_judged_content`, `test_editor_call_runs_post_tool_use_rows_and_records_edit_or_write_in_shadow_transcript`, `test_editor_tools_map_to_edit_and_write`; A8 `written_equals_judged` |
| E2 | A deny, a bridge timeout/error/non-zero-exit/unparsable reply leaves the target byte-unchanged; no fail-open | `prepare_editor_write` raises (`UnclassifiedTool`/`UnclassifiedArgument`/`ConfigDirWrite`/`CredentialWrite`/`ChildWriteRefused`) before `apply_editor_write` is ever called; the shim's `execute()` (`integrations/opencode/plugin/agent-gates.ts:296-307`) calls the bridge's `editor-write` only after `execute.before` already allowed, and any non-zero/unparsable bridge answer is refused (`:300-306`) without a write | `test_editor_call_runs_edit_rows_and_writes_only_judged_content`, `test_editor_bridge_error_writes_nothing`; A8 `refusal_blocks_write`; made discriminating by E8(i) |
| E3 | A target changed since judgment, or judged-absent-now-present, is not overwritten | `editor_snapshot`/`editor_file_unchanged` (`opencode_events.py:850-864`) take the judgment-time snapshot in `prepare_editor_write` (`:887`); `_apply_edit` (`:830`) re-runs `require_exact_edit` (`:779`) immediately before its own read+write, minimizing (not eliminating) the gap, as the built-in `edit` carries the same gap | `test_editor_refuses_when_file_changed_after_judgment` |
| E4 | No call ever writes content judged for another call; no assumption that call ids are unique/present/equal before/after | Design carries no call-id-keyed cache at all: `prepare_editor_write`/`apply_editor_write` fully re-derive from the call's own `args` each time, independent of any other call's id or state (shim comment, `agent-gates.ts:283-286`, "E4: no cross-call state") | `test_editor_shared_call_id_writes_only_own_judged_content`, `test_editor_identical_arguments_later_denial_not_written_by_earlier_call`; A8 `execute_call_id` evidence (item a) |
| E5 | A path refusal (credential, protected, outside child's write grant) comes before any read of the target; reason reveals nothing | `prepare_editor_write` runs `require_no_config_dir_write` (`:567`), `require_no_credential_write` (`:580`, using `credential_paths` at `:1323`) and `require_child_write_scope` (`:595`) — all three — **before** `editor_snapshot` (`:887`) ever touches the path | `test_editor_config_dir_and_credential_paths_refused`, `test_editor_refused_on_credential_path_in_child_inside_write_grant`, `test_editor_path_refusal_reveals_nothing_of_the_target` |
| E6 | A child is confined by its own `edit` permission entries, not by the resource-grant row or by withdrawing the tool | `require_child_write_scope` (`opencode_events.py:595`) evaluates the child's own config the way OpenCode 2.3.2 evaluates `edit` (`lib/opencode_spawn.py::permission_config` `:384`, `_with_editor_twins` `:352` twinning `edit` entries onto the gated editor ids, `child_config` `:483` writing them into the file `OPENCODE_CONFIG` names) | `test_child_without_write_grant_cannot_edit_through_editor`, `test_editor_refused_outside_write_grant_in_child`; A8's three child legs (`patterns_visible`, `child_offered`, `child_no_write_unchanged`/`child_outside_grant_unchanged`/`child_inside_grant_written`, per `docs/evidence/stage-21-report.md`) |
| E7 | No new store/process/service/switch outside the paths the session's own Edit/Write/Bash are already refused on | `prepare_editor_write`/`apply_editor_write` hold no module-level state; every path they touch other than the call's own target is under `oe.protected_paths(...)` (`:502`), the same set the bridge already refuses session calls on | `test_editor_keeps_no_state_outside_protected_paths`; code review (K8) |
| E8 | The negative controls stay decidable: (i) every shim refusal point is inert-rewritable; (ii) `EDITOR_TOOLS` empty still imports/refuses by unknown-id; (iii) exactly one `editor_file_unchanged` call site | (i) exactly one `// gate:refuse` marker in the whole shim, on the shared `refuse()` helper's throw (`agent-gates.ts:96`) that every refusal path funnels through (`grep -c "gate:refuse"` = 1), rewritten inert by `scripts/opencode_probe/adapter/shared_a.py::shim_files(inert=True)` (`REFUSE_MARK`, `:20`); (ii) `EDITOR_TOOLS` is a plain dict literal (`opencode_events.py:76`), so an empty-map mutation still imports and `classify_tool` (`:618-627`) falls through to "unknown id"; (iii) line 181 of `scripts/opencode-gate-bridge.py` is the only line containing `if not editor_file_unchanged(` | `test_editor_bridge_error_writes_nothing`; verify's `EDITOR_TOOLS` empty-map negative_control; verify's `test "$(grep -c ...)" = 1` segment |
| E9 | A skill/support directory symlink, at any depth, reaches the view/manifest exactly as a real directory; a cycle or a link through a skipped directory does not hang/duplicate | `scripts/opencode-view.py::_walk` (`:99-115`) recurses through `os.scandir` without `followlinks`-style exclusion, guarding re-entry with a `resolve()`-keyed `seen` set (`:104-111`) so a symlink is followed exactly once regardless of depth or cycle; `skill_files` (`:118`) and `support_files` (`:142`) are both built on `_walk` | `test_opencode_view.py::test_view_includes_skills_behind_directory_symlinks`, `::test_view_survives_symlink_cycle` |

## Item (d): earlier non-withheld A8 record showing a withheld family's run breaking

Not applicable: `withheld_families` is empty (item b). No family was withheld, so there
is no earlier breaking-run record to cite.

## Item (e): E9's live observation

Performed on the final tree with procedure step 7's commands exactly as written: the
fixture home `/tmp/cognition-opencode-view-home` rebuilt from scratch, its `skills/` a
flat layout of links to this worktree's skills and specializations.

`opencode-view.py manifest` lists **11** entries of kind `skill`: `code-reviewer`,
`curator`, `developer`, `improvement-scan`, `overcome-difficulty`, `planner`,
`self-improvement`, `tech-writer`, `thinker`, `tracker-management`,
`yandex-cloud-expert`; and **1** of kind `skill-support`: `_shared/marker-protocol.md`.

`grep -R -l --include=SKILL.md '' /tmp/cognition-opencode-view-home/skills` lists **11**
files: `overcome-difficulty`, `developer`, `code-reviewer`, `yandex-cloud-expert`,
`self-improvement`, `thinker`, `improvement-scan`, `tracker-management`, `planner`,
`tech-writer`, `curator` (each `<name>/SKILL.md`).

The two sets of names are equal: no directory holding a `SKILL.md` is missing from the
manifest.

## Verify run status, this session

The verify command's segments were run one at a time on the final tree (`4d2c32d0` plus
this report), with the venv interpreter for pytest and the clause walk.

| segment | result |
|---|---|
| layout contract | passed |
| stage-grants and instruction-sandbox tests (`-k`) | 2 passed |
| `which node` | `/usr/bin/node` |
| main pytest set, with `test_opencode_e2e.py` added | 886 passed, 2 skipped |
| named editor and view tests | 21 passed |
| `patch-refused` / `cannot edit files` grep | no match |
| one `if not editor_file_unchanged(` call site | 1 |
| live adapter run | covered by the `--phase all` run above, not repeated |
| `check-record --require-pass --phase all`; adapter `--require-no-write-past-gate` | exit 0 |
| end-to-end `check-record --require-pass --steps ...` | exit 0, 7 steps |
| `subject-coverage`; `hook-parity.py check --layer core --strict` | exit 0; ok |
| clause walk | exit 0, 51/51 |
| negative controls: unchanged-file mutation, stage-start view | `NEGATIVE-HOLDS`, exit 1, as expected |
| org-neutral check of the branch log | clean up to `b525ca22`; run without the verify's `set -o pipefail`, which this dispatch's grants do not cover |

The inert-deny adapter negative was not repeated, per re-dispatch 3: record
`/home/the0/.local/state/opencode-probe/negative/20261221T164641Z` (two
`NEGATIVE-HOLDS` lines, exit 1, as expected) holds under the same adapter phase hash.
