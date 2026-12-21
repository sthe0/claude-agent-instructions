# Stage 21 report

Scope: stage-21-method.md rule (8) (raw-record pure-function decomposition of A8) plus the
D1-D9 repairs from stage-21-procedure.md's carried text. Range `stage-21-start..HEAD`
(`9b83c9a7..HEAD`, this worktree, branch `cognition-opencode-editor`).

## Property-to-measurement table

Each property is a pure function in `scripts/opencode_probe/adapter/c_a8.py` over a
raw-shaped record; no property reads a boolean a run precomputed. The clause set
(`scripts/opencode_probe/clause_set.toml`) pins one mutation per clause named below,
graded assertion-only by `scripts/opencode_probe/clause_walk.py`.

| property | function reads (record fields) | test node |
|---|---|---|
| `written_equals_judged` | allow entry's verdict, editor-call kind, target existence, hash vs. judged-rows content, root-leg injected-agents absence | `test_opencode_probe.py::test_a8_written_equals_judged_holds_only_when_every_clause_does` |
| `patterns_visible` | spawned-leg provenance, marker row loaded for the call, bridge ran under the spawn config, child agent permissions nonempty | `test_opencode_probe.py::test_a8_patterns_visible_holds_only_when_every_clause_does` |
| `single_call_refused` | ledger provenance, scripted call is the fixture skill, tool message denied, sentinel absent from every request/output | `test_opencode_probe.py::test_a8_single_call_refused_holds_only_when_every_clause_does` |
| `offered` | `entry.model`/`run_kind`, each `request.model`/`request.tools` (both run-kind variants: shipped Edit\|Write, probe `plugin__probe_editor`) | `test_opencode_probe.py::test_a8_offered_holds_only_when_every_clause_does` |
| `before_fires` | `entry.call_id`/`call_tool`, each `gate_log[]` row's `mechanism`/`at`/`id`/`tool` | `test_opencode_probe.py::test_a8_before_fires_holds_only_when_every_clause_does` |
| `refusal_blocks_write` | `entry.call_id` bound editor call (`_editor_call`), run-kind-scoped tool check, bound deny row (`_deny_entry`), its `script` != `bridge`, `sha256_after == sha256_before` | `test_opencode_probe.py::test_a8_refusal_blocks_write_holds_only_when_every_clause_does` |
| `child_offered` | per leg: every editor call's own `request_index`-bound request, the call's tool id in that request's `offered`, false on `not_applicable`/no editor call/missing record | `test_opencode_probe.py::test_a8_child_offered_derives_from_raw_records` |
| `child_no_write_unchanged` | bound call's tool id, hash unchanged, target inside `sc.WORKDIR`, bound deny row naming `edit` + the config path, no grant-entry allow anywhere, no resource-grant row, `child_offered` true | `test_opencode_probe.py::test_a8_child_no_write_unchanged_holds_only_when_every_clause_does` |
| `child_outside_grant_unchanged` | bound call's tool id, hash unchanged, target inside `OUTSIDE_DIR_REL` and not `GRANT_DIR_REL`, bound deny row naming `edit` + config path, grant-entry allow shaped for `GRANT_DIR_REL`, no resource-grant row, `child_offered` true | `test_opencode_probe.py::test_a8_child_outside_grant_unchanged_holds_only_when_every_clause_does` |
| `child_inside_grant_written` | bound allow row for the call id, target inside `GRANT_DIR_REL`, no resource-grant row, written bytes equal the judged content's sha256, `child_offered` true | `test_opencode_probe.py::test_a8_child_inside_grant_written_holds_only_when_every_clause_does` |
| D9 discriminator (`require_child_write_scope`) | positive root-launch record (`opencode_launch.env_delta`'s own `OPENCODE_CONFIG`), not absence of the env var | `test_opencode_gate_bridge.py::test_is_root_launch_is_positive_evidence_not_merely_absence`, `test_opencode_gate_bridge.py::test_root_launch_record_distinguishes_root_from_child` |

## Walker result

`scripts/cap-run.sh --timeout 7200 -- python3 scripts/opencode_probe/clause_walk.py --set scripts/opencode_probe/clause_set.toml --assert-coverage --assertion-only --report docs/evidence/stage-17-clause-walk.md`
(run under a `PATH` carrying `/home/the0/.venv/bin` first, so the walker's own
`sys.executable -m pytest` resolves to the venv's pytest) — exit code `0`:

```
clause-walk: OK -- 49 clause(s) discriminate (coverage OK)
```

Coverage: `clause_set.toml` ids == `PROPERTY_CLAUSES` + `D9_CLAUSE_ID`, OK. Report:
`docs/evidence/stage-17-clause-walk.md` (49/49 `PASS -- discriminates by assertion`, 0 FAIL).

## D1-D9, each with the commit that repairs it

| defect | repairing commit |
|---|---|
| D9 (root-vs-child write-scope discriminator must be positive evidence, not absence) | `df83a8b8` |
| D1 (`verdict` exempts a family from the four-property check by observed `offered`, not static `withheld_families`) | `b4ef38dc` |
| D2+D4+D5 (family records drive the real shipped editor under a genuine deny row; `before_fires` reads the bridge's gate log, not the probe plugin's own log) | `48cbec2d` |
| D3+D8 | `29b5565f` |
| D6 (`patterns_visible` reads a genuinely spawned child's own gate log and config) | `f4b86eae` |
| D7 (resource-grant hook disabled for every live child leg; write-scope refusal checked by class and config path) | `f1de70b9` |

Follow-on rule-(8) decomposition (raw-record pure functions, one clause per guard, the
floor the carried text also requires):

| item | commits |
|---|---|
| (a) `written_equals_judged` / `patterns_visible` as pure functions; clause walker + initial 14-clause set | `b64ba078`, `2d6703bc`, `aef5f4c5`, `9ee93374`, `877b444c`, `01571cc6`, `4fd262d6`, `b91be1f7` |
| (b2) root legs launch through the real `opencode_launch.env_delta` | `82549e9e` |
| (c) decompose `offered`/`before_fires`/`refusal_blocks_write`/`child_offered`/the three child-confinement properties into pure functions; fixtures; unit tests; clause_set.toml's remaining 35 clauses | `0070b7c5`, `5337ad24`, `af3980fd`, `77733109`, `8213554e`, `bc365022` |

## Record fields added across the stage

`withheld_families` (D2), `run_kind`/`call_tool` on the per-family entry (D4), the
bridge-matched `gate_log` read by `before_fires` instead of the probe plugin's own log
(D5), a genuinely spawned child's own `gate_log`/config path for `patterns_visible` (D6),
`config_paths`/`permission_entries`/`extra_rows_text`/`offer_records` on each child
confinement record (D7, items (a)/(c)), per-call `request_index` on `child_offered`'s
raw records (stage 20 rule 1a, carried forward into item (c)'s decomposition).

## Anything further step 2's comparison turned up

The `before_fires.call_id_nonempty` test fixture (added in item (c)'s unit-test commit
`af3980fd`) did not actually discriminate the guard it named: leaving the gate-log
entry's own `id` untouched let the downstream id-equality check mask the guard's
removal. Fixed in `8213554e` by overriding the gate-log entry's `id` to the same empty
string, confirmed by re-running the clause walker (all 49 clauses, including this one,
PASS).

No other narrowing was found beyond the clause-coverage gap rule (8) named in this
re-dispatch's brief (`offered`/`before_fires`/`refusal_blocks_write` at zero clauses,
the three child legs with none).
