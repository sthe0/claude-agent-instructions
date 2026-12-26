"""Evaluate the method-statement rule against labelled sets: `run` judges a set N times and records
the replies; `check` turns a recorded result into a pass/fail against thresholds. `sample`, `items` and
`adjudicate` build an adjudicated set: a seeded sample of a confirmed set, the statements the judge
disagreed on (plus some it agreed on) put to the user, and the user's answers turned into a set and a
result `check` reads.

Difficulty removed: a reviewer rule is only as good as the share of planted defects it finds and the
share of clean statements it leaves alone, and a recorded result is only evidence for the set, the
commit and the instructions it was produced with. `check` therefore refuses a result whose pins differ
from the ones asked for, before it reads a single verdict; `adjudicate` refuses parts that were not
drawn, run and answered as recorded.

    method-statement-eval.py run   --kind orders|stage-briefs|plan-reviews|small-tasks|length
                                   --set SET.json --runs N --out RESULT.json [--config-root DIR] [--commit SHA]
                                   [--site-set SET]
    method-statement-eval.py check --kind orders|stage-briefs|plan-reviews|small-tasks|link-reading|length
                                   --results RESULT.json [thresholds] [pins]
                                   [--min-label LABEL=N ...] [--rule-rev FILE] [--site-set SET]
    method-statement-eval.py sample --kind K --set SET --seed N --count LABEL=N [--count ...]
                                   [--exclude IDS] [--exclude-sample FILE] (--out FILE --digest-file FILE | --verify FILE)
    method-statement-eval.py items --kind K --sample FILE --runs FILE --site-set SET --agreed N --seed N --out FILE
    method-statement-eval.py adjudicate --kind K --sample FILE --runs FILE --items FILE --answers FILE
                                   [the four again for a top-up] --agreed N --seed N [--seed N] --min-runs N
                                   --site-set SET --rule-rev FILE --samples-digest-file FILE
                                   --out-set FILE --out-results FILE --set-digest-file FILE

    method-statement-eval.py whole-collect --kind W --archive DIR [--exclude-tasks FILE] --out FILE --digest-file FILE
    method-statement-eval.py whole-build --kind W --from-set SET --out FILE --digest-file FILE
    method-statement-eval.py whole-build --kind W --candidates FILE --real N --planted N --pool FILE ...
                                   [--pool-exclude FILE] --seed N (--out FILE --digest-file FILE | --verify FILE)
    method-statement-eval.py whole-run --kind W --set FILE --runs N --max-calls N --out FILE [--commit SHA]
                                   [--carry-results FILE --carry-set FILE]
    method-statement-eval.py whole-items --kind W --set FILE --results FILE --out FILE
                                   (--passed N --planted N --seed N | --carry-items FILE)
    method-statement-eval.py whole-reading --kind W --items FILE --answers FILE --out FILE --digest-file FILE
    method-statement-eval.py check --kind whole-W --results FILE [--set FILE] [--reading FILE] --min-found X
                                   --max-flagged X --min-runs N --min-real N --min-planted N [--min-fit-real N]
                                   [pins] [--rule-rev FILE] [--items FILE --answers FILE --evidence FILE
                                   --passed N --planted N --seed N]

Whole texts (W is orders or stage-descriptions): a control of `judge_text` on real texts and on copies
of real texts with a method or a build statement planted. `whole-collect` or `whole-build --from-set`
gives the candidates, `whole-build` draws the set, `whole-run` reads each text N times, `whole-items`
gives the page a person reads, `whole-reading` turns the answers into labels, `check` decides
(`score_whole`). A larger `--real` under the same seed keeps the earlier draw, so a control of orders
short of `--min-fit-real` is enlarged by carrying: `whole-run` then asks the judge only of the added rows
and `whole-items` keeps the earlier tasks. Carrying needs a complete earlier result of the same kind, set
and run count whose every source commit has the frozen files of this one, clean on both sides.

`--evidence` replays how the page and the labels came from the results, for every version of the control:
{"kind": W, "versions": [{"set", "results", "items", "answers", "reading", "run_receipt",
"presentation_receipt", "return_receipt": {"path", "sha256"} each, "predecessor"}]}, paths relative to
the file and `predecessor` the sha256 of the results of the version before, or null. A receipt is
written by whoever witnessed the event, at the time: {"event": run|presentation|return, "at": an ISO
time with a zone} and, for a run, "results_sha256", "predecessor" and the result's own "kind",
"set_sha256", "runs", "commit", "commits" and "frozen_changed"; for a presentation, "items_sha256"; for
a return, "items_sha256" and "answers_sha256". The replay shows that the files agree with the receipts,
not that the receipts are the ones issued: compare their digests with those the issuer holds.

Site text (`--site-set`, orders and stage-briefs): a statement is judged beside the text of the other
rows of SET at its site: an orders row's source and side; a stage-briefs row's source and stage
(`stage N ...` field), leaving out the stage's means, method and procedure rows; any other row's whole
source. A result records the site set's sha256, the commit and whether a frozen file (`FROZEN_FILES`)
differed from that commit in the working tree; `--rule-rev FILE` (a file holding a commit) fails a
result recorded at a commit whose frozen files differ from it.

An answer row (JSON lines) is {item_id, rater, label: method|how-built|neither|undecided, comment,
items_sha256}. Every digest line written is `<sha256>  <base name>`, as `sha256sum -c` reads it.

Labelled set (orders, stage-briefs, plan-reviews): {"items": [{"id", "label": method|how_built|neither,
"text"}]}. Each item is judged in the place of its kind (customer side, brief, stage description).
An orders or stage-briefs set may also be JSON lines, one item per line, where the label `how-built`
is read as the verdict `how_built`; a line with any other label is refused.
`check` reads {"results": [{"id", "label", "reported": [verdict per run]}]}; a trial is found only when
the reported verdict is the item's own label, and a neither item is flagged on any other verdict.

small-tasks: items {"id", "text", "expected": small|substantive}; `run` asks the host model, with the
CLAUDE.md under --config-root in the prompt, and `check` compares the share that agree with the expected
class and refuses a result recorded under another root or other instruction digests (those of CLAUDE.md
and of every file under the root that it imports, transitively).
link-reading: {"results": [{"id", "required", "read"}]}; every item that required reading a linked record
must have read it. Recorded from a reviewer session, so there is no `run` for it.
length: {"runs": [{"orders": [{"id", "included", "old_chars", "new_chars"}]}]}; an order whose new rendering
is longer than the old by more than --tolerance-chars passes only when --excess-readings holds an
`irreducible` reading of it.

Pins, accepted by every `check`: --set (the result's recorded set sha256 must equal the file's, and its
rows must be the set's items with the set's labels), --set-digest-file (sha256sum format, looked up by
the set's base name), --commit. A result whose recorded `kind` is not the `--kind` asked for is refused.

Exit codes: 0 met; 1 below a threshold, a pin differs, or an excess is unread or removable; 2 usage
error or unreadable input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import subprocess
import sys
import tomllib
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agentctl import method_statement  # noqa: E402
from agentctl import plan as plan_mod  # noqa: E402
from agentctl import plan_refs  # noqa: E402

LABELLED_KINDS = {"orders": method_statement.CUSTOMER_SIDE, "stage-briefs": method_statement.BRIEF,
                  "plan-reviews": method_statement.STAGE_DESCRIPTION}
DEFECT_LABELS = (method_statement.METHOD, method_statement.HOW_BUILT)
LINE_SET_KINDS = ("orders", "stage-briefs")
LINE_LABEL_SPELLINGS = {"how-built": method_statement.HOW_BUILT}
INSTRUCTION_FILES = ("CLAUDE.md",)
AGENT_HOME_PREFIX = "~/.claude-agent/"
IMPORT_TOKEN = re.compile(r"(?:^|(?<=\s))@(\S+)")
SET_LABEL_SPELLINGS = {verdict: spelling for spelling, verdict in LINE_LABEL_SPELLINGS.items()}
UNDECIDED = "undecided"
ANSWER_LABELS = (method_statement.METHOD, "how-built", method_statement.NEITHER, UNDECIDED)
SMALL, SUBSTANTIVE = "small", "substantive"
REPO_ROOT = SCRIPTS_DIR.parent
FROZEN_FILES = ("scripts/agentctl/method_statement.py", "scripts/agentctl/grounding_judge.py",
                "scripts/method-statement-eval.py")
STAGE_FIELD = re.compile(r"^stage (\d+)\b")
SUB_PLAN_FIELD = re.compile(r"^stage \d+ (means|method|procedure)$")
ROW_FIELDS = ("id", "source", "text", "label", "reason", "side", "field", "kind")

WHOLE_KINDS = ("orders", "stage-descriptions")
WHOLE_PLACES = {"orders": method_statement.CUSTOMER_SIDE, "stage-descriptions": method_statement.STAGE_DESCRIPTION}
WHOLE_CHECK_KINDS = {"whole-orders": "orders", "whole-stage-descriptions": "stage-descriptions"}
WHOLE_READING_LABELS = ("fit", "unfit", "undecided")
WHOLE_MAX_CANDIDATE_CHARS = 40000
_STAGE_DESCRIPTION_FIELDS = (("title", "title"), ("place", "place"), ("result", "expected_result_image"),
                             ("material", "material"), ("invariants", "invariants"),
                             ("knowledge", "knowledge"), ("preconditions", "preconditions"),
                             ("done criterion", "done_criterion"), ("observation", "observation"))


class Usage(Exception):
    """Exit 2: a bad invocation or an input that cannot be read."""


class Unmet(Exception):
    """Exit 1: the result does not meet what was asked of it. `report` is printed before the reason."""

    def __init__(self, reason: str, report=()):
        super().__init__(reason)
        self.report = report


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_json(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Usage(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise Usage(f"{path}: expected a JSON object")
    return data


def _lines_text(rows) -> str:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows)


def head_commit() -> str:
    try:
        out = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True,
                             text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Usage(f"cannot read the HEAD commit (pass --commit): {exc}") from exc
    return out.stdout.strip()


def frozen_differ(commit: str, other: str | None = None):
    """Whether a frozen file differs between `commit` and `other` (the working tree when none); None
    when git cannot compare them, as for a commit this repository does not have."""
    command = ["git", "-C", str(REPO_ROOT), "diff", "--quiet", commit, *([other] if other else []),
               "--", *FROZEN_FILES]
    try:
        done = subprocess.run(command, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: False, 1: True}.get(done.returncode)


def _rule_rev(path) -> str:
    try:
        rev = Path(path).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise Usage(f"cannot read {path}: {exc}") from exc
    if not rev:
        raise Usage(f"{path} names no commit")
    return rev


def _count_pairs(pairs, option: str) -> dict:
    """`LABEL=N` pairs as {verdict: N}; `how-built` and `how_built` are one label."""
    counts: dict = {}
    for pair in pairs or ():
        label, sep, number = pair.partition("=")
        label = LINE_LABEL_SPELLINGS.get(label, label)
        if not sep or label not in (*DEFECT_LABELS, method_statement.NEITHER) or not number.isdigit():
            raise Usage(f"{option} {pair!r}: expected LABEL=N, LABEL one of method, how-built, neither")
        if label in counts:
            raise Usage(f"{option} names {label} twice")
        counts[label] = int(number)
    return counts


def _rng(*parts) -> random.Random:
    """A generator that depends on `parts` alone."""
    return random.Random(int(hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest(), 16))


def _imported_files(config_root: Path, text: str) -> list[str]:
    """The files under `config_root` that `text` imports with `@<path>` (a path relative to the root, or
    under the agent home `~/.claude-agent/`); an `@` token that names no file there is not an import."""
    found = []
    for token in IMPORT_TOKEN.findall(text):
        relative = token[len(AGENT_HOME_PREFIX):] if token.startswith(AGENT_HOME_PREFIX) else token
        path = (config_root / relative).resolve()
        if path.is_file() and path.is_relative_to(config_root.resolve()):
            found.append(str(path.relative_to(config_root.resolve())))
    return found


def instruction_digests(config_root: Path) -> dict:
    """The digest of each instruction file under `config_root`: `CLAUDE.md` and, transitively, every
    file it imports there."""
    digests: dict = {}
    pending = [name for name in INSTRUCTION_FILES if (config_root / name).is_file()]
    while pending:
        name = pending.pop()
        if name in digests:
            continue
        digests[name] = sha256_file(config_root / name)
        text = (config_root / name).read_text(encoding="utf-8", errors="replace")
        pending.extend(_imported_files(config_root, text))
    return dict(sorted(digests.items()))


# --- whole texts: collect ----------------------------------------------------------------------------


def _old_form_order_fields(order_obj, meta: dict) -> dict:
    fields = {"goal": str(meta.get("goal", "")), "done_criterion": str(meta.get("done_criterion", ""))}
    for i, r in enumerate(order_obj.requirements, start=1):
        fields[f"requirement_{i}"] = f"{r.text}\n{r.derivation}".strip()
    return fields


def _old_form_order_conditions(order_obj) -> str:
    return "\n\n".join(c.text for c in order_obj.constraints if (c.text or "").strip())


def _new_form_order_fields(order_obj) -> dict:
    return {s.label: s.text for s in method_statement.customer_side_whole_statements(order_obj, ())}


def _new_form_order_conditions(order_obj) -> str:
    return method_statement.order_conditions_text(order_obj, ())


def _collect_order_candidate(raw_meta: dict) -> dict | None:
    order_obj = plan_mod._parse_order(raw_meta.get("order"))
    if order_obj is None:
        order_obj = plan_mod.Order()  # a plan with no order table: an empty old form
    if plan_mod.is_two_sided(order_obj):
        return _ordered({"fields": _new_form_order_fields(order_obj),
                         "conditions": _new_form_order_conditions(order_obj)})
    return _ordered({"fields": _old_form_order_fields(order_obj, raw_meta),
                     "conditions": _old_form_order_conditions(order_obj)})


def _ordered(row: dict) -> dict:
    """`row` with the order of its fields written down. The set files are stored with sorted keys, so
    a row read back would otherwise join its fields alphabetically, and the measure would judge a text
    the engine never sends."""
    return {**row, "field_order": list(row["fields"])}


def _stage_description_fields(stage_raw: dict, index) -> dict:
    return {f"stage {index} {name}": str(stage_raw.get(key) or "") for name, key in _STAGE_DESCRIPTION_FIELDS}


def _collect_stage_candidate(raw: dict, task: str) -> dict | None:
    stages = raw.get("stage")
    if not isinstance(stages, list) or not stages:
        return None
    by_index: dict = {}
    for i, s in enumerate(stages):
        if not isinstance(s, dict):
            continue
        try:
            idx = int(s.get("index", i + 1))
        except (TypeError, ValueError):
            continue
        by_index[idx] = s
    if not by_index:
        return None
    chosen = _rng("whole-collect-stage", task, sorted(by_index)).choice(sorted(by_index))
    bound = by_index[chosen].get("binding_conditions")
    conditions = method_statement.conditions_text(
        str(b.get("text", "")) for b in (bound if isinstance(bound, list) else []) if isinstance(b, dict))
    return _ordered({"fields": _stage_description_fields(by_index[chosen], chosen), "conditions": conditions})


def _collect_candidate(kind: str, raw: dict, task: str) -> dict | None:
    meta = raw.get("meta")
    if not isinstance(meta, dict):
        return None
    if kind == "orders":
        return _collect_order_candidate(meta)
    return _collect_stage_candidate(raw, task)


def _archive_plans(archive_dir: Path) -> tuple[dict, int]:
    """{task id: (mtime, path, raw)} of the file modified last per task id (ties by name), among the
    `*.toml` files standing directly in `archive_dir` that parse, resolve and carry a task id; a
    skipped count of the rest. A field a plan keeps in a referenced file is read from that file, as
    the engine reads it; a plan whose reference no longer resolves is skipped, not judged on the
    reference's own spelling."""
    per_task: dict = {}
    skipped = 0
    for path in sorted(Path(archive_dir).glob("*.toml")):
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            raw = plan_refs.resolve_refs(raw, path.parent, None, index_path=path)[0]
        except (OSError, tomllib.TOMLDecodeError, plan_mod.PlanError):
            skipped += 1
            continue
        meta = raw.get("meta")
        task = meta.get("task_id") if isinstance(meta, dict) else None
        if not isinstance(task, str) or not task:
            skipped += 1
            continue
        key = (path.stat().st_mtime, path.name)
        prev = per_task.get(task)
        if prev is None or key >= (prev[0], prev[1].name):
            per_task[task] = (key[0], path, raw)
    return per_task, skipped


def whole_collect(kind: str, archive_dir, exclude_tasks=None, max_chars: int | None = None) -> tuple[list, dict]:
    max_chars = WHOLE_MAX_CANDIDATE_CHARS if max_chars is None else max_chars
    excluded = set()
    if exclude_tasks:
        try:
            excluded.update(line.strip() for line in Path(exclude_tasks).read_text(encoding="utf-8").splitlines())
        except OSError as exc:
            raise Usage(f"cannot read {exclude_tasks}: {exc}") from exc
    excluded.discard("")
    per_task, skipped = _archive_plans(archive_dir)
    rows, excluded_count, long_count = [], 0, 0
    for task in sorted(per_task):
        if task in excluded:
            excluded_count += 1
            continue
        _, path, raw = per_task[task]
        try:
            candidate = _collect_candidate(kind, raw, task)
        except Exception:
            candidate = None
        if candidate is None:
            skipped += 1
            continue
        total_chars = sum(len(t) for t in candidate["fields"].values()) + len(candidate["conditions"])
        if total_chars > max_chars:
            long_count += 1
            continue
        rows.append({"id": task, "task": task, "source": task, **candidate})
    counts = {"collected": len(rows), "skipped": skipped, "excluded": excluded_count, "too_long": long_count}
    return rows, counts


def cmd_whole_collect(args, runner, out) -> int:
    rows, counts = whole_collect(args.kind, args.archive, args.exclude_tasks)
    if not rows:
        raise Unmet(f"{args.archive}: no candidate texts collected ({counts})")
    name = Path(args.out).name
    if name in _digest_map(args.digest_file, missing_ok=True):
        raise Unmet(f"{args.digest_file} already has a line for {name}: a collection is made once")
    Path(args.out).write_text(_lines_text(rows), encoding="utf-8")
    _write_digest_line(args.digest_file, name, sha256_file(Path(args.out)))
    print(f"collected {len(rows)} into {args.out} (skipped {counts['skipped']}, excluded {counts['excluded']}, "
          f"too long {counts['too_long']})", file=out)
    return 0


# --- whole texts: build ------------------------------------------------------------------------------


WHOLE_LINE_KIND = {"orders": "orders", "stage-descriptions": "stage-briefs"}
WHOLE_PLANT_LABELS = ("planted-method", "planted-how-built")
WHOLE_REAL_LABEL = "real"
_STAGE_PLANTABLE_SUFFIXES = (" title", " result", " done criterion", " observation")


def _joined_fields(rows: list[dict]) -> dict:
    """The rows' texts by field, in the rows' order. A set holds a field as several rows, one per
    statement, so the statements of one field are joined and none replaces another."""
    parts: dict = {}
    for row in rows:
        parts.setdefault(row.get("field") or row["id"], []).append(row.get("text", ""))
    return {field: " ".join(texts) for field, texts in parts.items()}


def _from_set_order_rows(rows: list[dict]) -> list[dict]:
    by_source: dict = {}
    for row in rows:
        if row.get("side") != "customer":
            continue
        by_source.setdefault(row.get("source"), []).append(row)
    out = []
    for source in sorted(by_source):
        fields = _joined_fields(by_source[source])
        out.append(_ordered({"id": source, "task": source, "source": source, "fields": fields, "conditions": ""}))
    return out


def _from_set_stage_rows(rows: list[dict]) -> list[dict]:
    by_group: dict = {}
    for row in rows:
        field = row.get("field") or ""
        if SUB_PLAN_FIELD.match(field):
            continue
        m = STAGE_FIELD.match(field)
        if m:
            key = (row.get("source"), f"{row.get('source')} stage {m.group(1)}")
        elif row.get("kind") == "brief":
            key = (row.get("source"), row.get("source"))
        else:
            continue
        by_group.setdefault(key, []).append(row)
    out = []
    for source, task in sorted(by_group):
        fields = _joined_fields(by_group[(source, task)])
        out.append(_ordered({"id": task, "task": task, "source": source, "fields": fields, "conditions": ""}))
    return out


def whole_build_from_set(kind: str, set_path) -> list[dict]:
    """A candidate per site (an orders row's source among its customer-side rows; a stage-briefs row's
    source and stage, its sub-plan rows left out; a free brief's source, read at the place of a stage
    description), joining that site's rows' texts into one `fields` dict keyed by their own field name,
    the statements of one field in the set's order — the same site key `site_text` reads a statement
    beside."""
    rows = _line_rows(set_path, WHOLE_LINE_KIND[kind])
    return _from_set_order_rows(rows) if kind == "orders" else _from_set_stage_rows(rows)


def _plantable_fields(kind: str, fields: dict) -> list[str]:
    if kind == "stage-descriptions":
        return sorted(f for f in fields if f.endswith(_STAGE_PLANTABLE_SUFFIXES))
    return sorted(method_statement.side_of(method_statement.CUSTOMER_SIDE, fields))


def _pool_rows(kind: str, pool_paths, pool_exclude) -> dict:
    excluded = set()
    if pool_exclude:
        excluded.update(line.strip() for line in Path(pool_exclude).read_text(encoding="utf-8").splitlines())
    excluded.discard("")
    pools: dict = {method_statement.METHOD: [], method_statement.HOW_BUILT: []}
    for path in pool_paths or ():
        for row in _line_rows(path, WHOLE_LINE_KIND[kind]):
            item = _line_item(path, row)
            if item["id"] in excluded:
                continue
            if item["label"] in pools:
                pools[item["label"]].append(item["text"])
    return pools


_PLANT_KIND_LABEL = {"planted-method": method_statement.METHOD, "planted-how-built": method_statement.HOW_BUILT}


def _draw_whole_build(kind: str, candidates: list[dict], real_n: int, planted_n: int,
                       pools: dict, seed: int) -> list[dict]:
    if len(candidates) < real_n + planted_n:
        raise Unmet(f"{len(candidates)} candidates, fewer than {real_n} real + {planted_n} planted")
    # The counts stay out of the seed and the planted copies come first, so a larger --real keeps
    # every planted copy and every earlier real text of the draw.
    rng = _rng("whole-build-draw", [c["id"] for c in candidates], seed)
    order = list(range(len(candidates)))
    rng.shuffle(order)
    planted_idx, real_idx = order[:planted_n], order[planted_n:planted_n + real_n]
    half = (planted_n + 1) // 2
    plant_labels = [WHOLE_PLANT_LABELS[0]] * half + [WHOLE_PLANT_LABELS[1]] * (planted_n - half)
    out = [{**candidates[i], "kind": WHOLE_REAL_LABEL} for i in real_idx]
    for i, label in zip(planted_idx, plant_labels):
        row = candidates[i]
        eligible = _plantable_fields(kind, row["fields"])
        if not eligible:
            raise Unmet(f"{row['id']}: no plantable field for --kind {kind}")
        pool = pools.get(_PLANT_KIND_LABEL[label]) or []
        if not pool:
            raise Unmet(f"no pool text labelled {_PLANT_KIND_LABEL[label]} to plant")
        fields = dict(row["fields"])
        fields[rng.choice(eligible)] = rng.choice(pool)
        out.append({**row, "fields": fields, "kind": label})
    return out


def cmd_whole_build(args, runner, out) -> int:
    if args.from_set:
        if args.candidates or args.real is not None or args.planted is not None or args.verify:
            raise Usage("--from-set does not take --candidates/--real/--planted/--verify")
        if not (args.out and args.digest_file):
            raise Usage("whole-build --from-set needs --out and --digest-file")
        rows = whole_build_from_set(args.kind, args.from_set)
        if not rows:
            raise Unmet(f"{args.from_set}: no sites joined for --kind {args.kind}")
        name = Path(args.out).name
        if name in _digest_map(args.digest_file, missing_ok=True):
            raise Unmet(f"{args.digest_file} already has a line for {name}: a join is made once")
        Path(args.out).write_text(_lines_text(rows), encoding="utf-8")
        _write_digest_line(args.digest_file, name, sha256_file(Path(args.out)))
        print(f"joined {len(rows)} sites from {args.from_set} into {args.out}", file=out)
        return 0

    if not args.candidates:
        raise Usage("whole-build needs --from-set, or --candidates with --real/--planted/--seed")
    if args.real is None or args.planted is None or args.seed is None:
        raise Usage("whole-build --candidates needs --real, --planted and --seed")
    if args.verify and (args.out or args.digest_file):
        raise Usage("--verify takes the place of --out and --digest-file")
    if not args.verify and not (args.out and args.digest_file):
        raise Usage("whole-build --candidates needs --out and --digest-file, or --verify")
    candidates = _json_lines(args.candidates)
    pools = _pool_rows(args.kind, args.pool, args.pool_exclude)
    built = _draw_whole_build(args.kind, candidates, args.real, args.planted, pools, args.seed)
    text = _lines_text(built)
    if args.verify:
        try:
            same = Path(args.verify).read_text(encoding="utf-8") == text
        except OSError as exc:
            raise Usage(f"cannot read {args.verify}: {exc}") from exc
        if not same:
            raise Unmet(f"{args.verify} is not the draw of these arguments")
        print(f"verified: {args.verify} is the draw", file=out)
        return 0
    name = Path(args.out).name
    if name in _digest_map(args.digest_file, missing_ok=True):
        raise Unmet(f"{args.digest_file} already has a line for {name}: a set is built once")
    Path(args.out).write_text(text, encoding="utf-8")
    _write_digest_line(args.digest_file, name, sha256_file(Path(args.out)))
    print(f"built {len(built)} ({args.real} real, {args.planted} planted) into {args.out}", file=out)
    return 0


# --- whole texts: run ---------------------------------------------------------------------------------


def _whole_text(kind: str, row: dict) -> str:
    """One text for `judge_text`, the row's own fields joined the same way the engine joins a whole
    text's statements (`method_statement._join_statements_text`)."""
    place = WHOLE_PLACES[kind]
    fields = row["fields"]
    order = [f for f in row.get("field_order") or [] if f in fields]
    order += [f for f in fields if f not in order]
    statements = [method_statement.Statement(field, place, fields[field]) for field in order]
    return method_statement._join_statements_text(statements)


VERDICT_ANSWER, SIDE_ANSWER = "verdict", "customer_side"
_TRIAL_KEYS = ("stops", "unread", "reasons", "remarks", "answers", "unconfirmed", "quotes")


def _trial(reply: dict | None) -> dict:
    """One trial of a reading: which answers stopped it (the verdict on the whole text, the second
    answer on the fields `side_of` names), whether that second answer was not free with no quote found
    in those fields, and the quotes found there; a quote found only outside those fields is kept as a
    remark. An unread trial is a stop that no answer made. None is a trial never asked: an unread one
    with no reason, written as None."""
    if reply is None or reply["verdict"] == method_statement.COULD_NOT_READ:
        return {"stops": True, "unread": True, "reasons": reply and reply.get("reason", ""), "remarks": [],
                "answers": [], "unconfirmed": False, "quotes": []}
    side = reply.get("side") or {}
    answers = ([VERDICT_ANSWER] if reply["verdict"] != method_statement.RESULT_NAMED else []) + \
        ([SIDE_ANSWER] if side.get("stops") else [])
    outside = [{"quote": quote, "verdict": method_statement.SIDE_NOT_FREE, "reason": ""}
               for quote in side.get("elsewhere", [])]
    return {"stops": bool(answers), "unread": False, "reasons": reply.get("reason", ""),
            "remarks": [*reply.get("remarks", []), *outside], "answers": answers,
            "unconfirmed": bool(side.get("unconfirmed")), "quotes": side.get("quotes", [])}


def _trial_holds(trial: dict) -> bool:
    """Whether the parts of a recorded trial agree as in one `_trial` writes; the text it is about, and
    so which fields it was asked about, is not looked at."""
    flags = [trial[key] for key in ("stops", "unread", "unconfirmed")]
    answers, quotes, remarks, reason = (trial[key] for key in ("answers", "quotes", "remarks", "reasons"))
    if not all(isinstance(flag, bool) for flag in flags):
        return False
    if trial["unread"]:
        return trial["stops"] and not trial["unconfirmed"] and answers == quotes == remarks == [] and \
            (reason is None or isinstance(reason, str))
    if not (isinstance(reason, str) and isinstance(remarks, list) and isinstance(quotes, list)
            and all(isinstance(r, dict) for r in remarks)
            and all(isinstance(q, dict) and isinstance(q.get("field"), str) and isinstance(q.get("quote"), str)
                    for q in quotes)):
        return False
    on_side = answers in ([SIDE_ANSWER], [VERDICT_ANSWER, SIDE_ANSWER])
    return ((on_side or answers in ([], [VERDICT_ANSWER])) and trial["stops"] == bool(answers)
            and not (on_side and not quotes) and not (trial["unconfirmed"] and quotes))


def _by_id(rows, where, key: str = "id") -> dict:
    """`rows` by id, once every row has one and no two share it: a map alone would hide either."""
    ids = [row.get(key) if isinstance(row, dict) else None for row in rows]
    if not all(isinstance(i, str) and i for i in ids) or len(ids) != len(set(ids)):
        raise Unmet(f"{where} holds a row without an id, or two rows with one id")
    return dict(zip(ids, rows))


def whole_readings(results: dict, kind: str, set_path=None) -> dict:
    """The readings of a whole-text result by id: the one rule of which recorded readings may be carried
    into another result, shown to a person or counted. Refused for another kind, a repeated or missing
    id, a row that is not of the set at `set_path`, and a trial that is missing any of its parts."""
    if results.get("kind") != kind:
        raise Unmet(f"the result records kind {results.get('kind')!r}, not {kind!r}")
    rows, runs = results.get("readings"), results.get("runs")
    if not isinstance(rows, list) or not rows:
        raise Usage("the result holds no readings")
    readings = _by_id(rows, "the result")
    if not isinstance(runs, int) or isinstance(runs, bool) or runs < 1:
        raise Unmet(f"the result records {runs!r} runs")
    for i, row in readings.items():
        if row.get("kind") not in (WHOLE_REAL_LABEL, *WHOLE_PLANT_LABELS):
            raise Unmet(f"the reading of {i} has the kind {row.get('kind')!r}")
        vectors = [row.get(key) for key in _TRIAL_KEYS]
        if not all(isinstance(v, list) and len(v) == runs for v in vectors):
            raise Unmet(f"the reading of {i} is incomplete: it does not hold {runs} trials in every part")
        if not all(_trial_holds(dict(zip(_TRIAL_KEYS, trial))) for trial in zip(*vectors)):
            raise Unmet(f"the reading of {i} holds a trial that no reply gives")
    never_asked = _never_asked(rows)
    if results.get("unasked") != never_asked:
        raise Unmet(f"the result counts {results.get('unasked')} trial(s) never asked, its readings {never_asked}")
    if set_path is not None:
        if results.get("set_sha256") != sha256_file(Path(set_path)):
            raise Unmet(f"the result names set digest {results.get('set_sha256')!r}, not the digest of {set_path}")
        kinds = {i: row.get("kind", WHOLE_REAL_LABEL) for i, row in _by_id(_json_lines(set_path), set_path).items()}
        differ = sorted(i for i in kinds.keys() | readings.keys()
                        if i not in readings or readings[i]["kind"] != kinds.get(i))
        if differ:
            raise Unmet(f"the readings are not of the rows of {set_path}: {', '.join(differ[:5])}")
    return readings


def _never_asked(readings) -> int:
    return sum(reason is None for reading in readings for reason in reading["reasons"])


def _carried(args, commit: str, frozen_changed) -> tuple[dict, dict, set]:
    """The rows of `--carry-set` and the readings `--carry-results` holds of them, both by id, and the
    commits they were read at. Refused unless they were read as many times and under the very rule,
    committed, that reads the added rows."""
    carried = load_json(args.carry_results)
    readings = whole_readings(carried, args.kind, args.carry_set)
    if carried["runs"] != args.runs:
        raise Unmet(f"{args.carry_results} was read {carried['runs']} times, not --runs {args.runs}")
    _require_rule(carried, commit, committed=True)
    if frozen_changed is not False:
        raise Unmet(f"the frozen files here differ from {commit}, or cannot be compared: nothing may be carried")
    return _by_id(_json_lines(args.carry_set), args.carry_set), readings, _commits(carried)


def whole_run(args, runner) -> dict:
    if bool(args.carry_results) != bool(args.carry_set):
        raise Usage("--carry-results and --carry-set go together")
    set_path = Path(args.set)
    candidates = _by_id(_json_lines(set_path), set_path)
    place = WHOLE_PLACES[args.kind]
    commit = args.commit or head_commit()
    result = {"kind": args.kind, "set_name": set_path.name, "set_sha256": sha256_file(set_path),
              "commit": commit, "commits": [commit], "runs": args.runs, "max_calls": args.max_calls,
              "frozen_changed": frozen_differ(commit)}
    carried_rows, carried_readings = {}, {}
    if args.carry_results:
        carried_rows, carried_readings, commits = _carried(args, commit, result["frozen_changed"])
        result.update(commits=sorted({commit, *commits}), carried_set_sha256=sha256_file(Path(args.carry_set)),
                      carried_results_sha256=sha256_file(Path(args.carry_results)))
    added = [i for i, row in candidates.items() if carried_rows.get(i) != row]
    runner = runner if runner is not None else method_statement.default_runner()
    sides = {i: method_statement.side_of(place, candidates[i]["fields"]) for i in added}
    most = {i: method_statement.most_calls(place, sides[i]) for i in added}
    without_repeats = sum(most.values()) * args.runs
    if without_repeats > args.max_calls:
        raise Unmet(f"{len(added)} items x {args.runs} runs = up to {without_repeats} calls, "
                    f"over --max-calls {args.max_calls}")
    calls = 0

    def counted(*call, **options):
        nonlocal calls
        calls += 1
        return runner(*call, **options)

    readings = []
    for i, row in candidates.items():
        if i not in added:
            readings.append(carried_readings[i])
            continue
        text = _whole_text(args.kind, row)
        reading = {"id": row["id"], "kind": row.get("kind", WHOLE_REAL_LABEL), **{k: [] for k in _TRIAL_KEYS}}
        for _ in range(args.runs):
            reply = None
            for _attempt in range(2):  # an unread trial is asked once more
                if calls + most[i] > args.max_calls:
                    break
                reply = method_statement.judge_text(text, place, conditions=row.get("conditions", ""),
                                                    side=sides[i], runner=counted, cache=None)
                if reply["verdict"] != method_statement.COULD_NOT_READ:
                    break
            for key, value in _trial(reply).items():
                reading[key].append(value)
        readings.append(reading)
    result["calls_used"] = calls
    result["unasked"] = _never_asked(readings)  # the repeat asks left them no call; carried ones included
    result["readings"] = readings
    return result


def cmd_whole_run(args, runner, out) -> int:
    if args.runs < 1:
        raise Usage("--runs must be at least 1")
    result = whole_run(args, runner)
    Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"ran {len(result['readings'])} items x {args.runs} runs ({result['calls_used']} calls) into "
          f"{args.out}", file=out)
    return 0


# --- whole texts: items ------------------------------------------------------------------------------


def _item(kind: str, row: dict, reading: dict) -> dict:
    """One task of the page: the whole text a human reads to label it, the answers that stopped it in
    any trial, the quotes of the second answer found in the fields it was asked about, each with its
    field, and how many of its trials no answer was read in."""
    quotes = []
    for found in reading["quotes"]:
        quotes += [q for q in found if q not in quotes]
    return {"id": row["id"], "task": row.get("task", row["id"]), "kind": row.get("kind", WHOLE_REAL_LABEL),
            "stopped": any(reading["stops"]), "text": _whole_text(kind, row),
            "answers": sorted({a for answers in reading["answers"] for a in answers}), "quotes": quotes,
            "unread": sum(reading["unread"])}


def whole_items(args) -> list[dict]:
    """Every real text stopped in any reading, plus a seeded sample of the never-stopped real texts and of
    the planted texts, each item carrying the whole text a human reads to label it. With `--carry-items`
    no sample is drawn: every earlier task is kept as it was and a task is added only for a real text
    stopped in any reading that the earlier page does not hold. An earlier task that the set and the
    result would show otherwise now is refused: its answer was given to another text or reading."""
    candidates = _by_id(_json_lines(args.set), args.set)
    by_id = whole_readings(load_json(args.results), args.kind, args.set)
    stopped_ids = {i for i, reading in by_id.items() if any(reading["stops"])}
    reals = sorted((row for row in candidates.values() if row.get("kind", WHOLE_REAL_LABEL) == WHOLE_REAL_LABEL),
                   key=lambda row: row["id"])
    if args.carry_items:
        if args.passed is not None or args.planted is not None or args.seed is not None:
            raise Usage("--carry-items draws no sample: it does not take --passed/--planted/--seed")
        earlier = _by_id(_json_lines(args.carry_items), args.carry_items)
        stale = [i for i, item in earlier.items()
                 if i not in candidates or item != _item(args.kind, candidates[i], by_id[i])]
        if stale:
            raise Unmet(f"the earlier task(s) {', '.join(stale[:5])} no longer show the text and the reading of "
                        f"{args.set}: an answer to them cannot be kept")
        added = [_item(args.kind, row, by_id[row["id"]]) for row in reals
                 if row["id"] in stopped_ids and row["id"] not in earlier]
        return sorted([*earlier.values(), *added], key=lambda item: item["id"])
    if args.passed is None or args.planted is None or args.seed is None:
        raise Usage("whole-items needs --passed, --planted and --seed, or --carry-items")
    planted = sorted((row for row in candidates.values() if row.get("kind", WHOLE_REAL_LABEL) != WHOLE_REAL_LABEL),
                     key=lambda row: row["id"])
    never_stopped = [row for row in reals if row["id"] not in stopped_ids]
    if len(never_stopped) < args.passed:
        raise Unmet(f"{len(never_stopped)} never-stopped real candidates, fewer than --passed {args.passed}")
    if len(planted) < args.planted:
        raise Unmet(f"{len(planted)} planted candidates, fewer than --planted {args.planted}")
    rng = _rng("whole-items-draw", sorted(candidates), args.passed, args.planted, args.seed)
    drawn_passed = rng.sample(never_stopped, args.passed) if args.passed else []
    drawn_planted = rng.sample(planted, args.planted) if args.planted else []
    stopped_real = [row for row in reals if row["id"] in stopped_ids]
    chosen = {row["id"]: row for row in (*stopped_real, *drawn_passed, *drawn_planted)}
    items = [_item(args.kind, row, by_id[row["id"]]) for row in chosen.values()]
    return sorted(items, key=lambda item: item["id"])


def cmd_whole_items(args, runner, out) -> int:
    items = whole_items(args)
    Path(args.out).write_text(_lines_text(items), encoding="utf-8")
    print(f"drew {len(items)} items into {args.out}", file=out)
    return 0


def whole_reading(args) -> list[dict]:
    """A human's fit/unfit/undecided label per item, pinned to the exact items file it was read from."""
    items = {row["id"]: row for row in _json_lines(args.items)}
    items_sha = sha256_file(Path(args.items))
    answers = {row.get("item_id"): row for row in _json_lines(args.answers)}
    for item_id, answer in answers.items():
        if answer.get("items_sha256") != items_sha:
            raise Unmet(f"{item_id}: answer's items_sha256 does not match {args.items}")
        if answer.get("label") not in WHOLE_READING_LABELS:
            raise Unmet(f"{item_id}: label {answer.get('label')!r} is not one of {WHOLE_READING_LABELS}")
    missing = sorted(item_id for item_id in items if item_id not in answers)
    if missing:
        raise Unmet(f"{len(missing)} item(s) with no answer: {', '.join(missing[:5])}")
    rows = [{"id": item_id, "kind": item.get("kind", WHOLE_REAL_LABEL), "stopped": item.get("stopped"),
             "label": answers[item_id]["label"], "rater": answers[item_id].get("rater", ""),
             "comment": answers[item_id].get("comment", "")} for item_id, item in items.items()]
    return sorted(rows, key=lambda row: row["id"])


def cmd_whole_reading(args, runner, out) -> int:
    rows = whole_reading(args)
    Path(args.out).write_text(_lines_text(rows), encoding="utf-8")
    _write_digest_line(args.digest_file, Path(args.out).name, sha256_file(Path(args.out)))
    print(f"recorded {len(rows)} readings into {args.out}", file=out)
    return 0


# --- run -------------------------------------------------------------------------------------------


def _read_set(path) -> tuple:
    """The rows of a set file and whether they came as JSON lines: a JSON object holds them under
    `items`; any other file is read one JSON object per line."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise Usage(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and ("items" in data or "id" not in data):
        return data.get("items"), False
    return _json_lines(path, text), True


def _json_lines(path, text=None) -> list[dict]:
    if text is None:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise Usage(f"cannot read {path}: {exc}") from exc
    rows = []
    # Not splitlines(): it also cuts a row at U+2028, U+2029 or U+0085, which JSON may hold unescaped.
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise Usage(f"{path}:{number}: neither a JSON object with items nor JSON lines ({exc})") from exc
        if not isinstance(row, dict):
            raise Usage(f"{path}:{number}: expected a JSON object")
        rows.append(row)
    return rows


def _line_item(path, row: dict) -> dict:
    """A JSON lines row as an item: its label in the verdict's spelling, refused when it is no verdict."""
    label = LINE_LABEL_SPELLINGS.get(row.get("label"), row.get("label"))
    if label not in (*DEFECT_LABELS, method_statement.NEITHER):
        raise Usage(f"{path}: item {row.get('id')!r} has the label {row.get('label')!r}, not one of "
                    f"{', '.join((*DEFECT_LABELS, method_statement.NEITHER, *LINE_LABEL_SPELLINGS))}")
    if not isinstance(row.get("id"), str) or not isinstance(row.get("text"), str):
        raise Usage(f"{path}: item {row.get('id')!r} needs a string id and a string text")
    return {**row, "label": label}


def _items(path, kind=None) -> list[dict]:
    items, lines = _read_set(path)
    if not isinstance(items, list) or not items:
        raise Usage(f"{path}: no items")
    if lines:
        if kind not in LINE_SET_KINDS:
            raise Usage(f"{path}: a JSON lines set is read for --kind {'|'.join(LINE_SET_KINDS)} only")
        items = [_line_item(path, row) for row in items]
    return items


def _line_rows(path, kind) -> list[dict]:
    """The rows of a JSON lines set as written, each checked to read as an item, with unique ids."""
    rows, lines = _read_set(path)
    if not lines or kind not in LINE_SET_KINDS:
        raise Usage(f"{path}: expected a JSON lines set of --kind {'|'.join(LINE_SET_KINDS)}")
    if not rows:
        raise Usage(f"{path}: no items")
    ids = [_line_item(path, row)["id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise Usage(f"{path}: an id stands on more than one line")
    return rows


def site_text(kind: str, row: dict, site_rows: list) -> str:
    """The text of the other rows of `site_rows` at `row`'s site: same source and, for orders, same
    side; for stage-briefs, same stage without the stage's sub-plan rows, or the whole source for a row
    of no stage. Only the statements, never their labels or reasons."""
    stage = STAGE_FIELD.match(row.get("field") or "") if kind == "stage-briefs" else None

    def at_site(other: dict) -> bool:
        if other.get("id") == row.get("id") or other.get("source") != row.get("source"):
            return False
        if kind == "orders":
            return other.get("side") == row.get("side")
        if stage is None:
            return True
        field = other.get("field") or ""
        other_stage = STAGE_FIELD.match(field)
        return bool(other_stage) and other_stage.group(1) == stage.group(1) and not SUB_PLAN_FIELD.match(field)

    return "\n\n".join(other["text"] for other in site_rows if at_site(other))


def _site_rows(path, kind) -> list[dict]:
    if kind not in LINE_SET_KINDS:
        raise Usage(f"--site-set is read for --kind {'|'.join(LINE_SET_KINDS)} only")
    rows, lines = _read_set(path)
    if not lines or not rows:
        raise Usage(f"{path}: expected a JSON lines set")
    return rows


def _small_task_class(text: str, claude_md: str, runner) -> str:
    prompt = (
        "Below are an agent's global instructions, then a task. Classify the task by the instructions' "
        'weight classes as "small" (a small change) or "substantive". Answer with one JSON object '
        '{"class": "small" | "substantive"} and nothing else.\n\nInstructions:\n'
        f"{claude_md}\n\nTask:\n{text}\n")
    from agentctl import grounding_judge as GJ

    def parse(reply: str) -> str:
        value = GJ._reply_object(reply).get("class")
        if value not in (SMALL, SUBSTANTIVE):
            raise ValueError(f"class {value!r} is neither {SMALL} nor {SUBSTANTIVE}")
        return value

    try:
        return GJ._ask("small_task_class", prompt, runner, parse)
    except GJ.JudgeUnavailable:
        return method_statement.COULD_NOT_READ


def run_kind(args, runner) -> dict:
    set_path = Path(args.set)
    items = _items(set_path, args.kind)
    runner = runner if runner is not None else method_statement.default_runner()
    config_root = Path(args.config_root) if args.config_root else None
    result = {"kind": args.kind, "set_name": set_path.name, "set_sha256": sha256_file(set_path),
              "commit": args.commit or head_commit(), "runs": args.runs}
    result["frozen_changed"] = frozen_differ(result["commit"])
    site_rows = None
    if args.site_set:
        site_rows = _site_rows(args.site_set, args.kind)
        result.update(site_set_name=Path(args.site_set).name, site_set_sha256=sha256_file(Path(args.site_set)))
    if config_root is not None:
        digests = instruction_digests(config_root)
        if not digests:
            raise Usage(f"no instruction file ({', '.join(INSTRUCTION_FILES)}) under {config_root}")
        result["config_root"] = str(config_root)
        result["instruction_digests"] = digests
    if args.kind in LABELLED_KINDS:
        place = LABELLED_KINDS[args.kind]
        result["results"] = []
        for it in items:
            site = site_text(args.kind, it, site_rows) if site_rows is not None else ""
            replies = [method_statement.judge(it["text"], place, site=site, runner=runner)
                       for _ in range(args.runs)]
            result["results"].append({"id": it["id"], "label": it["label"],
                                      "reported": [r["verdict"] for r in replies],
                                      "reasons": [r["reason"] for r in replies]})
    elif args.kind == "small-tasks":
        if config_root is None:
            raise Usage("run --kind small-tasks needs --config-root")
        claude_md = (config_root / "CLAUDE.md").read_text(encoding="utf-8")
        result["results"] = [
            {"id": it["id"], "expected": it["expected"],
             "reported": [_small_task_class(it["text"], claude_md, runner) for _ in range(args.runs)]}
            for it in items]
    elif args.kind == "length":
        orders = [{"id": it["id"], "included": bool(it.get("included", True)),
                   "old_chars": len(it["old"]), "new_chars": len(it["new"])} for it in items]
        result["runs"] = [{"orders": orders} for _ in range(args.runs)]
    else:
        raise Usage(f"--kind {args.kind} has no run mode; its results are recorded from a reviewer session")
    return result


# --- sample, items, adjudicate -----------------------------------------------------------------------


def _digest_name(line: str):
    parts = line.split(None, 1)
    return parts[1].strip().lstrip("*") if len(parts) == 2 else None


def _digest_map(path, missing_ok: bool = False) -> dict:
    path = Path(path)
    if missing_ok and not path.exists():
        return {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise Usage(f"cannot read {path}: {exc}") from exc
    return {_digest_name(line): line.split(None, 1)[0] for line in lines if _digest_name(line)}


def _write_digest_line(path, name: str, sha: str) -> None:
    """Put `<sha>  <name>` in the digest file, in place of a line of that name; other lines stay."""
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    kept = [line for line in lines if _digest_name(line) != name]
    path.write_text("".join(f"{line}\n" for line in [*kept, f"{sha}  {name}"]), encoding="utf-8")


def _excluded_ids(args) -> set:
    excluded = set()
    if args.exclude:
        try:
            excluded.update(line.strip() for line in Path(args.exclude).read_text(encoding="utf-8").splitlines())
        except OSError as exc:
            raise Usage(f"cannot read {args.exclude}: {exc}") from exc
    if args.exclude_sample:
        excluded.update(row.get("id") for row in _json_lines(args.exclude_sample))
    excluded.discard("")
    return excluded


def draw_sample(args) -> str:
    """The seeded draw of `--count` statements per label, spread over the sources, as JSON lines in the
    set's order. It depends only on the set's bytes, the exclusions, the counts and the seed."""
    set_path = Path(args.set)
    rows = _line_rows(set_path, args.kind)
    counts = _count_pairs(args.count, "--count")
    if not counts:
        raise Usage("sample needs at least one --count LABEL=N")
    excluded = _excluded_ids(args)
    rng = _rng("sample", sha256_file(set_path), sorted(excluded), sorted(counts.items()), args.seed)
    chosen = set()
    for label, wanted in sorted(counts.items()):
        pool = sorted((r for r in rows if _line_item(set_path, r)["label"] == label and r["id"] not in excluded),
                      key=lambda r: r["id"])
        if len(pool) < wanted:
            raise Unmet(f"{len(pool)} statements labelled {label} are left to draw, fewer than {wanted}")
        rng.shuffle(pool)
        by_source: dict = {}
        for r in pool:
            by_source.setdefault(r.get("source"), []).append(r)
        queues = list(by_source.values())
        picked: list = []
        while len(picked) < wanted:
            for queue in queues:
                if queue and len(picked) < wanted:
                    picked.append(queue.pop(0))
        chosen.update(r["id"] for r in picked)
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["id"] in chosen)


def cmd_sample(args, runner, out) -> int:
    if args.verify and (args.out or args.digest_file):
        raise Usage("--verify takes the place of --out and --digest-file")
    if not args.verify and not (args.out and args.digest_file):
        raise Usage("sample needs --out and --digest-file, or --verify")
    if args.verify:
        drawn = draw_sample(args)
        try:
            same = Path(args.verify).read_text(encoding="utf-8") == drawn
        except OSError as exc:
            raise Usage(f"cannot read {args.verify}: {exc}") from exc
        if not same:
            raise Unmet(f"{args.verify} is not the draw of these arguments")
        print(f"verified: {args.verify} is the draw", file=out)
        return 0
    name = Path(args.out).name
    if name in _digest_map(args.digest_file, missing_ok=True):
        raise Unmet(f"{args.digest_file} already has a line for {name}: a sample is drawn once")
    drawn = draw_sample(args)
    Path(args.out).write_text(drawn, encoding="utf-8")
    _write_digest_line(args.digest_file, name, sha256_file(Path(args.out)))
    print(f"drew {len(drawn.splitlines())} statements into {args.out}", file=out)
    return 0


def _check_runs(runs: dict, runs_path, kind: str, sample_path, site_set) -> None:
    """Refuse a runs file recorded for another kind, another sample or another site set."""
    if runs.get("kind") != kind:
        raise Unmet(f"{runs_path} records kind {runs.get('kind')!r}, not {kind!r}")
    if runs.get("set_sha256") != sha256_file(Path(sample_path)):
        raise Unmet(f"{runs_path} was not recorded for the sample {sample_path}")
    recorded = runs.get("site_set_sha256")
    if not recorded or recorded != sha256_file(Path(site_set)):
        raise Unmet(f"{runs_path} records the site set {recorded or 'none'}, not the sha256 of {site_set}")


def tasks_text(kind: str, sample_path, runs_path, site_set, agreed: int, seed: int) -> str:
    """The task file: every sample statement with a reading that differs from its set label, and
    `agreed` statements drawn from those whose readings all agree, in one seeded order."""
    sample = _line_rows(sample_path, kind)
    runs = load_json(runs_path)
    _check_runs(runs, runs_path, kind, sample_path, site_set)
    site_rows = _site_rows(site_set, kind)
    by_id = {r.get("id"): r for r in runs.get("results") or []}
    disagreed, agreeing = [], []
    for row in sample:
        reading = by_id.get(row["id"])
        if reading is None:
            raise Unmet(f"{runs_path} has no readings of {row['id']}")
        label = _line_item(sample_path, row)["label"]
        reasons = reading.get("reasons") or [""] * len(reading["reported"])
        task = {"id": row["id"], "text": row["text"], "site": site_text(kind, row, site_rows),
                "label": SET_LABEL_SPELLINGS.get(label, label), "reason": row.get("reason", ""),
                "readings": [{"verdict": v, "explanation": e} for v, e in zip(reading["reported"], reasons)]}
        (disagreed if any(v != label for v in reading["reported"]) else agreeing).append(task)
    rng = _rng("items", sha256_file(Path(sample_path)), sha256_file(Path(runs_path)), agreed, seed)
    tasks = disagreed + rng.sample(agreeing, min(agreed, len(agreeing)))
    rng.shuffle(tasks)
    return json.dumps({"tasks": tasks}, indent=2, ensure_ascii=False) + "\n"


def cmd_items(args, runner, out) -> int:
    text = tasks_text(args.kind, args.sample, args.runs, args.site_set, args.agreed, args.seed)
    Path(args.out).write_text(text, encoding="utf-8")
    print(f"wrote {len(json.loads(text)['tasks'])} tasks into {args.out}", file=out)
    return 0


def _answers(answers_path, items_path, tasks: list) -> dict:
    """{item id: answer}: one answer per task, for this task file, with a label the set can hold."""
    items_sha = sha256_file(Path(items_path))
    task_ids = {t["id"] for t in tasks}
    answers: dict = {}
    for a in _json_lines(answers_path):
        item = a.get("item_id")
        if a.get("items_sha256") != items_sha:
            raise Unmet(f"the answer to {item} in {answers_path} was given for another task file than {items_path}")
        if a.get("label") not in ANSWER_LABELS:
            raise Unmet(f"the answer to {item} has the label {a.get('label')!r}, not one of {', '.join(ANSWER_LABELS)}")
        if item not in task_ids or item in answers:
            raise Unmet(f"{answers_path}: {item} is not a task of {items_path}, or is answered twice")
        answers[item] = a
    unanswered = sorted(task_ids - set(answers))
    if unanswered:
        raise Unmet(f"no answer to {', '.join(unanswered)} in {answers_path}")
    return answers


def _adjudicated_part(args, sample_path, runs_path, items_path, answers_path, seed, rule_rev, samples) -> list:
    """The checked statements of one part: (sample row, set label, readings, commit, answer or None,
    readings agreed)."""
    runs = load_json(runs_path)
    _check_runs(runs, runs_path, args.kind, sample_path, args.site_set)
    if samples.get(Path(sample_path).name) != runs.get("set_sha256"):
        raise Unmet(f"the sample digest of {runs_path} is not listed for {Path(sample_path).name} "
                    f"in {args.samples_digest_file}")
    if runs.get("frozen_changed") is not False:
        raise Unmet(f"{runs_path} was recorded with a frozen file changed in the working tree, or unknown")
    if frozen_differ(runs.get("commit") or "", rule_rev) is not False:
        raise Unmet(f"{runs_path} was recorded at {runs.get('commit')}, whose frozen files differ from {rule_rev}")
    try:
        items_text = Path(items_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise Usage(f"cannot read {items_path}: {exc}") from exc
    if items_text != tasks_text(args.kind, sample_path, runs_path, args.site_set, args.agreed, seed):
        raise Unmet(f"{items_path} is not the task file items computes for this part")
    answers = _answers(answers_path, items_path, json.loads(items_text)["tasks"])
    by_id = {r.get("id"): r for r in runs.get("results") or []}
    part = []
    for row in _line_rows(sample_path, args.kind):
        reading = by_id[row["id"]]
        if len(reading["reported"]) < args.min_runs:
            raise Unmet(f"{runs_path} has fewer than {args.min_runs} readings of {row['id']}")
        label = _line_item(sample_path, row)["label"]
        part.append((row, SET_LABEL_SPELLINGS.get(label, label), reading, runs.get("commit"),
                     answers.get(row["id"]), all(v == label for v in reading["reported"])))
    return part


def adjudicate(args) -> tuple:
    """(set text, result, summary lines), after every part has been checked; nothing is written here."""
    if not (len(args.sample) == len(args.runs) == len(args.items) == len(args.answers) == len(args.seed)):
        raise Usage("--sample, --runs, --items, --answers and --seed are given once per part")
    parts = list(zip(args.sample, args.runs, args.items, args.answers, args.seed))
    if len(parts) > 2:
        raise Unmet(f"{len(parts)} parts; a draw and one top-up at most")
    rule_rev = _rule_rev(args.rule_rev)
    samples = _digest_map(args.samples_digest_file)
    statements = []
    for part in parts:
        statements.extend(_adjudicated_part(args, *part, rule_rev, samples))
    ids = [row["id"] for row, *_ in statements]
    if len(ids) != len(set(ids)):
        raise Unmet("a statement stands in two parts")
    set_rows, results, commits = [], [], set()
    relabelled = left_out = unread = read_agreed = read_differed = 0
    for row, set_label, reading, commit, answer, agreed in statements:
        commits.add(commit)
        label, reason = set_label, row.get("reason", "")
        if answer is None:
            unread += 1
        else:
            label, reason = answer["label"], answer.get("comment") or reason
            if agreed:
                read_agreed += 1
                read_differed += label != set_label
            if label == UNDECIDED:
                left_out += 1
                continue
            relabelled += label != set_label
        set_rows.append({**{k: row[k] for k in ROW_FIELDS if k in row}, "label": label, "reason": reason})
        results.append({"id": row["id"], "label": LINE_LABEL_SPELLINGS.get(label, label),
                        "reported": reading["reported"], "reasons": reading.get("reasons", [])})
    set_text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in set_rows)
    result = {"kind": args.kind, "set_name": Path(args.out_set).name,
              "set_sha256": hashlib.sha256(set_text.encode("utf-8")).hexdigest(),
              "site_set_name": Path(args.site_set).name, "site_set_sha256": sha256_file(Path(args.site_set)),
              "commits": sorted(commits), "runs": args.min_runs, "results": results}
    if len(commits) == 1:
        result["commit"] = next(iter(commits))
    summary = [f"relabelled: {relabelled}", f"left out (undecided): {left_out}",
               f"accepted on agreement unread: {unread}",
               f"agreed statements read: {read_agreed}, of them differed: {read_differed}"]
    return set_text, result, summary


def cmd_adjudicate(args, runner, out) -> int:
    set_text, result, summary = adjudicate(args)
    Path(args.out_set).write_text(set_text, encoding="utf-8")
    Path(args.out_results).write_text(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                      encoding="utf-8")
    _write_digest_line(args.set_digest_file, result["set_name"], result["set_sha256"])
    for line in summary:
        print(line, file=out)
    return 0


# --- check -----------------------------------------------------------------------------------------


def _digest_entry(digest_file: Path, name: str) -> str:
    entry = _digest_map(digest_file).get(name)
    if entry is None:
        raise Unmet(f"{digest_file} has no digest line for {name}")
    return entry


def check_pins(results: dict, args) -> None:
    """Refuse a result recorded for another set, another set file or another commit."""
    recorded = results.get("set_sha256")
    if args.set:
        actual = sha256_file(Path(args.set))
        if recorded != actual:
            raise Unmet(f"the result's recorded set digest {recorded} is not the sha256 {actual} of {args.set}")
    if args.set_digest_file:
        name = Path(args.set).name if args.set else results.get("set_name")
        if not name:
            raise Usage("--set-digest-file needs --set or a result that records its set name")
        entry = _digest_entry(Path(args.set_digest_file), name)
        if recorded != entry:
            raise Unmet(f"the result's recorded set digest {recorded} differs from {entry} in {args.set_digest_file}")
        if args.set and sha256_file(Path(args.set)) != entry:
            raise Unmet(f"{args.set} no longer has the digest {entry} listed in {args.set_digest_file}")
    if args.commit:
        got = results.get("commit") or ""
        if not (got == args.commit or (len(args.commit) >= 7 and got.startswith(args.commit))):
            raise Unmet(f"the result was recorded at commit {got or 'none'}, not {args.commit}")
    if args.site_set:
        recorded_site, actual = results.get("site_set_sha256"), sha256_file(Path(args.site_set))
        if recorded_site != actual:
            raise Unmet(f"the result records the site set {recorded_site or 'none'}, not the sha256 {actual} "
                        f"of {args.site_set}")
    if args.rule_rev:
        _require_rule(results, _rule_rev(args.rule_rev), committed=args.kind in WHOLE_CHECK_KINDS)


def _commits(results: dict) -> set:
    """Every commit a recorded reading of `results` came from."""
    return {*(results.get("commits") or []), *([results["commit"]] if results.get("commit") else [])}


def _require_rule(results: dict, rev: str, *, committed: bool) -> None:
    """Refuse a result one of whose commits had other frozen files than `rev`; with `committed`, also one
    read while the frozen files of the working tree were not those of its commit."""
    commits = sorted(_commits(results))
    if not commits:
        raise Unmet(f"the result records no commit to compare with {rev}")
    for commit in commits:
        if frozen_differ(commit, rev) is not False:
            raise Unmet(f"the frozen files at {commit} differ from {rev}, or cannot be compared")
    if committed and results.get("frozen_changed") is not False:
        raise Unmet("the result was read with frozen files that differed from its commit, or could not be compared")


def check_min_labels(results: dict, args, out: list) -> None:
    """Each `--min-label LABEL=N`: at least N statements of that label, in the set when --set is given,
    else in the result's rows."""
    counts = _count_pairs(args.min_label, "--min-label")
    if args.set:
        labels = [it.get("label") for it in _items(Path(args.set), args.kind)]
    else:
        labels = [r.get("label") for r in results.get("results") or []]
    short = []
    for label, wanted in sorted(counts.items()):
        have = labels.count(label)
        out.append(f"labelled {label}: {have} (min {wanted})")
        if have < wanted:
            short.append(f"{have} statements labelled {label}, fewer than {wanted}")
    if short:
        raise Unmet("; ".join(short))


def _share(hits: int, total: int) -> float:
    return hits / total if total else 0.0


def _runs_floor(rows: list, min_runs: int) -> None:
    short = [r["id"] for r in rows if len(r["reported"]) < min_runs]
    if short:
        raise Unmet(f"fewer than {min_runs} runs for: {', '.join(map(str, short))}")


def check_labelled(results: dict, args, out: list) -> None:
    if args.min_found is None or args.max_flagged is None:
        raise Usage(f"--kind {args.kind} needs --min-found and --max-flagged")
    rows = results.get("results")
    if not isinstance(rows, list) or not rows:
        raise Usage("the result holds no items")
    allowed = (*DEFECT_LABELS, method_statement.NEITHER)
    for r in rows:
        if r.get("label") not in allowed or not isinstance(r.get("reported"), list):
            raise Usage(f"item {r.get('id')!r}: label must be one of {', '.join(allowed)} with a reported list")
    _runs_floor(rows, args.min_runs)
    problems = []
    for label in DEFECT_LABELS:
        trials = [v for r in rows if r["label"] == label for v in r["reported"]]
        if not trials:
            problems.append(f"no items labelled {label}")
            continue
        share = _share(sum(v == label for v in trials), len(trials))
        out.append(f"found {label}: {share:.3f} of {len(trials)} trials (min {args.min_found})")
        if share < args.min_found:
            problems.append(f"found share of {label} {share:.3f} is below {args.min_found}")
    clean = [v for r in rows if r["label"] == method_statement.NEITHER for v in r["reported"]]
    if not clean:
        problems.append("no items labelled neither")
    else:
        share = _share(sum(v != method_statement.NEITHER for v in clean), len(clean))
        out.append(f"flagged neither: {share:.3f} of {len(clean)} trials (max {args.max_flagged})")
        if share > args.max_flagged:
            problems.append(f"flagged share {share:.3f} is above {args.max_flagged}")
    if problems:
        raise Unmet("; ".join(problems))


def check_small_tasks(results: dict, args, out: list) -> None:
    if args.config_root is None or args.min_share is None or args.min_items is None:
        raise Usage("--kind small-tasks needs --config-root, --min-share and --min-items")
    root = Path(args.config_root)
    recorded_root = results.get("config_root")
    if not recorded_root or Path(recorded_root).resolve() != root.resolve():
        raise Unmet(f"the result was recorded under config root {recorded_root}, not {args.config_root}")
    recorded = results.get("instruction_digests")
    if not isinstance(recorded, dict) or not recorded:
        raise Unmet("the result records no instruction digests")
    current = instruction_digests(root)
    differing = sorted(name for name in {*recorded, *current} if recorded.get(name) != current.get(name))
    if differing:
        raise Unmet(f"instruction file {', '.join(differing)} under {args.config_root} differs from the one "
                    "the result was recorded with")
    rows = results.get("results")
    if not isinstance(rows, list):
        raise Usage("the result holds no items")
    if len(rows) < args.min_items:
        raise Unmet(f"{len(rows)} items, fewer than {args.min_items}")
    _runs_floor(rows, args.min_runs)
    trials = [(r["expected"], v) for r in rows for v in r["reported"]]
    share = _share(sum(e == v for e, v in trials), len(trials))
    out.append(f"small-task class agreement: {share:.3f} of {len(trials)} trials (min {args.min_share})")
    if share < args.min_share:
        raise Unmet(f"agreement {share:.3f} is below {args.min_share}")


def check_link_reading(results: dict, args, out: list) -> None:
    rows = results.get("results")
    if not isinstance(rows, list) or not rows:
        raise Usage("the result holds no items")
    required = [r for r in rows if r.get("required")]
    if not required:
        raise Unmet("no item required reading a linked record")
    unread = [str(r.get("id")) for r in required if not r.get("read")]
    out.append(f"link reading: {len(required) - len(unread)} of {len(required)} required links read")
    if unread:
        raise Unmet(f"required link not read: {', '.join(unread)}")


def check_length(results: dict, args, out: list) -> None:
    if args.tolerance_chars is None or args.excess_readings is None or args.min_orders is None:
        raise Usage("--kind length needs --tolerance-chars, --excess-readings and --min-orders")
    runs = results.get("runs")
    if not isinstance(runs, list) or not runs:
        raise Usage("the result holds no runs")
    if len(runs) < args.min_runs:
        raise Unmet(f"{len(runs)} runs, fewer than {args.min_runs}")
    readings = {r.get("id"): r for r in load_json(args.excess_readings).get("readings", [])}
    included, excess = {}, {}
    for run in runs:
        for o in run.get("orders", []):
            included[o["id"]] = included.get(o["id"], True) and bool(o.get("included"))
            over = o["new_chars"] - o["old_chars"]
            if over > args.tolerance_chars:
                excess[o["id"]] = max(excess.get(o["id"], 0), over)
    count = sum(1 for v in included.values() if v)
    out.append(f"length: {count} orders included, {len(excess)} longer than the old rendering "
               f"by more than {args.tolerance_chars} chars")
    problems = []
    if count < args.min_orders:
        problems.append(f"{count} orders included, fewer than {args.min_orders}")
    for order_id, over in sorted(excess.items()):
        reading = readings.get(order_id)
        if reading is None:
            problems.append(f"excess of {over} chars in {order_id} has no reading")
        elif reading.get("reading") != "irreducible":
            problems.append(f"excess of {over} chars in {order_id} is read as {reading.get('reading')!r}, not irreducible")
    if problems:
        raise Unmet("; ".join(problems))


def _whole_labels(path, readings: dict) -> dict:
    """The human label of each text at `path`, refused for a text that is not of the result."""
    rows = _by_id(_json_lines(path), path) if path else {}
    for i, row in rows.items():
        if i not in readings or row.get("label") not in WHOLE_READING_LABELS:
            raise Unmet(f"{path}: {i} is not a text of the result labelled one of {WHOLE_READING_LABELS}")
    return {i: row["label"] for i, row in rows.items()}


def _compare_share(hits: int, total: int, limit: float) -> int:
    """-1, 0 or 1 as the exact share is below, at or above `limit`."""
    share, bound = Fraction(hits, total), Fraction(str(limit))
    return (share > bound) - (share < bound)


def score_whole(results: dict, readings: dict, labels: dict, args) -> tuple[list, list, list]:
    """The report of a whole-text result and its grounds of refusal: a shortfall of real texts, kept
    apart because only it may be cured by adding texts, and every other one.

    Planted texts: the trials an answer stopped, both kinds pooled, over all planted trials; the share of
    each kind is printed for information. Real texts: the stopped trials over all trials of the texts a
    human did not read as unfit; an undecided text stays in, and the share without such texts is printed
    for comparison. An unread trial is a miss for a planted text and a stop for a real one. Fewer real
    texts than `--min-fit-real` left makes their share provisional: it is printed and decides nothing."""
    if results["runs"] < args.min_runs:
        raise Unmet(f"the texts were read {results['runs']} times, fewer than {args.min_runs} runs")
    if results["unasked"]:
        raise Unmet(f"{results['unasked']} trial(s) were never asked: the repeat asks used up --max-calls; "
                    f"run again with room for them")
    real = sorted(i for i, r in readings.items() if r["kind"] == WHOLE_REAL_LABEL)
    planted = sorted(i for i in readings if i not in real)
    if len(real) < args.min_real:
        raise Unmet(f"{len(real)} real texts, fewer than --min-real {args.min_real}")
    if len(planted) < args.min_planted:
        raise Unmet(f"{len(planted)} planted texts, fewer than --min-planted {args.min_planted}")
    unlabelled = [i for i in real if any(readings[i]["stops"]) and i not in labels]
    if unlabelled:
        raise Unmet(f"stopped real text(s) with no reading: {', '.join(unlabelled)}")

    def trials(ids, key):
        return [value for i in ids for value in readings[i][key]]

    def found(ids):
        return sum(bool(answers) for answers in trials(ids, "answers")), len(trials(ids, "answers"))

    lines, short, failures = [], [], []
    for label in WHOLE_PLANT_LABELS:
        ids = [i for i in planted if readings[i]["kind"] == label]
        if ids:
            lines.append("found {}: {}/{} ({:.3f})".format(label, *found(ids), _share(*found(ids))))
    if planted:
        pooled = "{}/{} ({:.3f})".format(*found(planted), _share(*found(planted)))
        lines.append(f"found pooled: {pooled}")
        if _compare_share(*found(planted), args.min_found) < 0:
            failures.append(f"found share of pooled planted trials {pooled} is below {args.min_found}")
    for name, ids in (("real", real), ("planted", planted)):
        total = len(trials(ids, "stops"))
        by_answer = ", ".join(f"{answer} {sum(answer in a for a in trials(ids, 'answers'))}"
                              for answer in (VERDICT_ANSWER, SIDE_ANSWER))
        lines += [f"unread {name}: {sum(trials(ids, 'unread'))} of {total} trials "
                  f"(counted as stopped for real, as not found for planted)",
                  f"stops {name}: {by_answer} of {total} trials",
                  f"unconfirmed customer side {name}: {sum(trials(ids, 'unconfirmed'))} of {total} trials"]
    left = [i for i in real if labels.get(i) != "unfit"]
    if args.min_fit_real is not None:
        lines.append(f"fit real texts: {len(left)} (min {args.min_fit_real})")
        if len(left) < args.min_fit_real:
            short.append(f"{len(left)} real texts left after the unfit ones, fewer than --min-fit-real "
                         f"{args.min_fit_real}")

    def flagged(ids):
        stops = trials(ids, "stops")
        return sum(stops), len(stops), f"{_share(sum(stops), len(stops)):.3f}" if stops else "undefined"

    hits, total, share = flagged(left)
    lines.append(f"flagged real: {share} ({hits}/{total})" + (" provisional" if short else ""))
    lines.append("without undecided: {2} ({0}/{1})".format(*flagged([i for i in left if labels.get(i) != UNDECIDED])))
    if not short and not total:
        failures.append("no real trials left to compute a flagged share")
    elif not short and _compare_share(hits, total, args.max_flagged) > 0:
        failures.append(f"flagged share {hits}/{total} ({share}) is above {args.max_flagged}")
    return lines, short, failures


def check_whole(results: dict, args, out: list) -> None:
    """The decision of `score_whole` on the result, after the history of its human readings is replayed
    where `--evidence` gives it."""
    if args.min_found is None or args.max_flagged is None:
        raise Usage("a whole check needs --min-found and --max-flagged")
    if args.min_real is None or args.min_planted is None:
        raise Usage("a whole check needs --min-real and --min-planted")
    readings = whole_readings(results, WHOLE_CHECK_KINDS[args.kind], args.set)
    labels = _whole_labels(args.reading, readings)
    if args.evidence is not None:
        replay_evidence(args)
    lines, short, failures = score_whole(results, readings, labels, args)
    out += lines
    if short or failures:
        raise Unmet("; ".join([*failures, *short]), report=lines)


# --- check: the history of a whole-text control ------------------------------------------------------


REPLAY_FILES, REPLAY_DRAW = ("items", "answers", "evidence"), ("passed", "planted", "seed")
SHOWN_FILES = ("set", "results", "items", "answers", "reading")
RECEIPTS = ("run_receipt", "presentation_receipt", "return_receipt")


def _evidence_versions(args) -> list[dict]:
    """The versions `--evidence` lists, the first presentation and each enlargement after it: every file
    as a path, its bytes being those of the digest recorded beside it. Paths are relative to the
    evidence file. The last version is the one given on the command line."""
    evidence = load_json(args.evidence)
    versions = evidence.get("versions")
    if evidence.get("kind") != WHOLE_CHECK_KINDS[args.kind] or not isinstance(versions, list) or not versions:
        raise Unmet(f"{args.evidence} lists no versions of a control of {WHOLE_CHECK_KINDS[args.kind]}")
    found = []
    for number, version in enumerate(versions, start=1):
        files = {"number": number, "predecessor": version.get("predecessor")}
        for name in (*SHOWN_FILES, *RECEIPTS):
            entry = version.get(name) or {}
            files[name] = Path(args.evidence).parent / str(entry.get("path"))
            if not files[name].is_file() or sha256_file(files[name]) != entry.get("sha256"):
                raise Unmet(f"version {number}: its {name} is missing or is not the file recorded")
        found.append(files)
    for name in SHOWN_FILES:
        if sha256_file(found[-1][name]) != sha256_file(getattr(args, name)):
            raise Unmet(f"--{name} is not the {name} of the last version in {args.evidence}")
    return found


def _receipt_time(files: dict, name: str, after, **witnessed) -> datetime:
    """When the event of a receipt happened. The receipt must name exactly what the event saw, by digest,
    and must not be older than the event it follows."""
    receipt = load_json(files[name])
    wanted = {"event": name.removesuffix("_receipt"), **witnessed}
    differ = [key for key, value in wanted.items() if key not in receipt or receipt[key] != value]
    if differ:
        raise Unmet(f"version {files['number']}: its {name} differs from the files in {', '.join(differ)}")
    try:
        at = datetime.fromisoformat(receipt.get("at"))
    except (TypeError, ValueError):
        at = None
    if at is None or at.tzinfo is None:
        raise Unmet(f"version {files['number']}: its {name} gives no time with a zone in `at`")
    if after is not None and at < after:
        raise Unmet(f"version {files['number']}: its {name} is not in order: {at} is before {after}")
    return at


def _require_growth(args, files: dict, previous: dict) -> None:
    """Refuse an enlargement that is not one of a control of orders short of real texts and nothing else,
    or that changed anything it was to keep: a row, its readings, an answer. `args` scores every version,
    so --min-real is the size of the first draw."""
    before, after = load_json(previous["results"]), load_json(files["results"])
    earlier, readings = (_by_id(result["readings"], "the result") for result in (before, after))
    _, short, failures = score_whole(before, earlier, _whole_labels(previous["reading"], earlier), args)
    if args.kind != "whole-orders" or not short or failures:
        raise Unmet(f"version {files['number']}: the control before it could not be enlarged: "
                    + ("; ".join(failures) or "it was not short of real texts"))
    old_rows, rows, old_labels, labels = (
        _by_id(_json_lines(path), path)
        for path in (previous["set"], files["set"], previous["reading"], files["reading"]))
    added = rows.keys() - old_rows.keys()
    if not (all(rows.get(i) == row and readings[i] == earlier[i] for i, row in old_rows.items())
            and all(labels.get(i) == row for i, row in old_labels.items())
            and added and all(readings[i]["kind"] == WHOLE_REAL_LABEL for i in added)):
        raise Unmet(f"version {files['number']}: it does not keep every earlier row, reading and answer and "
                    f"add real texts alone")


def replay_evidence(args) -> None:
    """Refuse a control whose shown tasks and human reading do not follow, byte for byte, from the results
    its receipts name. Every version is rebuilt: the first page from the draw `--passed`, `--planted`
    and `--seed`, a later one from the page before it. Nothing is drawn anew, written or judged. The
    receipts are taken as given: whether they are the ones issued then is for their issuer to say."""
    kind, previous, at = WHOLE_CHECK_KINDS[args.kind], None, None
    versions = _evidence_versions(args)
    rev = _rule_rev(args.rule_rev) if args.rule_rev else load_json(args.results).get("commit")
    for files in versions:
        where = f"version {files['number']}"
        digest = {name: sha256_file(files[name]) for name in SHOWN_FILES}
        results = load_json(files["results"])
        whole_readings(results, kind, files["set"])
        _require_rule(results, rev, committed=True)
        predecessor = sha256_file(previous["results"]) if previous else None
        if not files["predecessor"] == results.get("carried_results_sha256") == predecessor:
            raise Unmet(f"{where}: it does not name the result before it")
        at = _receipt_time(files, "run_receipt", at, results_sha256=digest["results"], predecessor=predecessor,
                           **{k: results.get(k) for k in ("kind", "set_sha256", "runs", "commit", "commits",
                                                     "frozen_changed")})
        if previous:
            _require_growth(args, files, previous)
        items = whole_items(SimpleNamespace(
            kind=kind, set=files["set"], results=files["results"], carry_items=previous and previous["items"],
            **{option: None if previous else getattr(args, option) for option in REPLAY_DRAW}))
        if _lines_text(items).encode("utf-8") != files["items"].read_bytes():
            raise Unmet(f"{where}: its items are not the tasks its set and result give")
        if _by_id(_json_lines(files["answers"]), files["answers"], "item_id").keys() != {i["id"] for i in items}:
            raise Unmet(f"{where}: its answers are not one to each item")
        if _lines_text(whole_reading(SimpleNamespace(**files))).encode("utf-8") != files["reading"].read_bytes():
            raise Unmet(f"{where}: its reading is not the one its answers give")
        at = _receipt_time(files, "presentation_receipt", at, items_sha256=digest["items"])
        at = _receipt_time(files, "return_receipt", at, items_sha256=digest["items"],
                           answers_sha256=digest["answers"])
        previous = files


CHECKS = {"orders": check_labelled, "stage-briefs": check_labelled, "plan-reviews": check_labelled,
          "small-tasks": check_small_tasks, "link-reading": check_link_reading, "length": check_length,
          "whole-orders": check_whole, "whole-stage-descriptions": check_whole}


def check_set_rows(results: dict, args) -> None:
    """Refuse a result whose rows are not the set's items with the set's labels: a dropped, an added or a
    relabelled row would turn the thresholds into a statement about another set."""
    set_items = {it.get("id"): it for it in _items(Path(args.set), args.kind)}
    if args.kind == "length":
        runs = results.get("runs")
        row_sets = [(f"run {i}", run.get("orders", [])) for i, run in enumerate(runs or [], start=1)]
    else:
        row_sets = [("results", results.get("results") or [])]
    for where, rows in row_sets:
        ids = [r.get("id") for r in rows]
        if len(ids) != len(set(ids)) or set(ids) != set(set_items):
            missing = sorted(map(str, set(set_items) - set(ids)))
            extra = sorted(map(str, set(ids) - set(set_items)))
            raise Unmet(f"{where} are not the items of {args.set} (missing {missing}, not in the set {extra})")
        for r in rows:
            item = set_items[r["id"]]
            for key in ("label", "expected"):
                if key in item and r.get(key) != item[key]:
                    raise Unmet(f"{where} item {r['id']} has {key} {r.get(key)!r}, the set has {item[key]!r}")
            if args.kind == "length" and bool(r.get("included")) != bool(item.get("included", True)):
                raise Unmet(f"{where} item {r['id']} differs from the set in `included`")


def run_check(args) -> list:
    replay = [getattr(args, option) for option in (*REPLAY_FILES, *REPLAY_DRAW)]
    if any(value is not None for value in replay) and (
            None in (*replay, args.set, args.reading) or args.kind not in WHOLE_CHECK_KINDS):
        raise Usage("--items, --answers, --evidence, --passed, --planted and --seed go together, for a whole kind, "
                    "beside --set and --reading")
    results = load_json(args.results)
    expected_kind = WHOLE_CHECK_KINDS.get(args.kind, args.kind)
    if results.get("kind") != expected_kind:
        raise Unmet(f"the result records kind {results.get('kind')!r}, not {expected_kind!r}")
    check_pins(results, args)
    if args.set and args.kind not in WHOLE_CHECK_KINDS:
        check_set_rows(results, args)
    out: list = []
    CHECKS[args.kind](results, args, out)
    if args.min_label:
        check_min_labels(results, args, out)
    return out


def cmd_run(args, runner, out) -> int:
    if args.runs < 1:
        raise Usage("--runs must be at least 1")
    result = run_kind(args, runner)
    Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"recorded {args.runs} runs of {args.kind} in {args.out}", file=out)
    return 0


def cmd_check(args, runner, out) -> int:
    for line in run_check(args):
        print(line, file=out)
    print(f"met: {args.kind}", file=out)
    return 0


# --- command line ------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="method-statement-eval.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="judge a labelled set N times and record the replies")
    run.add_argument("--kind", required=True, choices=sorted(CHECKS))
    run.add_argument("--set", required=True)
    run.add_argument("--runs", type=int, default=3)
    run.add_argument("--out", required=True)
    run.add_argument("--config-root")
    run.add_argument("--commit")
    run.add_argument("--site-set")
    line_kinds = sorted(LINE_SET_KINDS)
    sample = sub.add_parser("sample", help="draw a seeded sample of a JSON lines set, once")
    sample.add_argument("--kind", required=True, choices=line_kinds)
    sample.add_argument("--set", required=True)
    sample.add_argument("--seed", required=True, type=int)
    sample.add_argument("--count", action="append", required=True)
    sample.add_argument("--exclude")
    sample.add_argument("--exclude-sample")
    sample.add_argument("--out")
    sample.add_argument("--digest-file")
    sample.add_argument("--verify")
    items = sub.add_parser("items", help="the tasks of a sample for the user: disagreements and agreed ones")
    items.add_argument("--kind", required=True, choices=line_kinds)
    items.add_argument("--sample", required=True)
    items.add_argument("--runs", required=True)
    items.add_argument("--site-set", required=True)
    items.add_argument("--agreed", required=True, type=int)
    items.add_argument("--seed", required=True, type=int)
    items.add_argument("--out", required=True)
    adj = sub.add_parser("adjudicate", help="turn answered parts into a set and a result check reads")
    adj.add_argument("--kind", required=True, choices=line_kinds)
    for part_option in ("--sample", "--runs", "--items", "--answers"):
        adj.add_argument(part_option, action="append", required=True)
    adj.add_argument("--seed", action="append", required=True, type=int)
    adj.add_argument("--agreed", required=True, type=int)
    adj.add_argument("--min-runs", required=True, type=int)
    for option in ("--site-set", "--rule-rev", "--samples-digest-file", "--out-set", "--out-results",
                   "--set-digest-file"):
        adj.add_argument(option, required=True)
    build = sub.add_parser("whole-build", help="a candidates file from a site-key join, or a seeded planted set")
    build.add_argument("--kind", required=True, choices=WHOLE_KINDS)
    build.add_argument("--from-set")
    build.add_argument("--candidates")
    build.add_argument("--real", type=int)
    build.add_argument("--planted", type=int)
    build.add_argument("--pool", action="append")
    build.add_argument("--pool-exclude")
    build.add_argument("--seed", type=int)
    build.add_argument("--out")
    build.add_argument("--digest-file")
    build.add_argument("--verify")
    collect = sub.add_parser("whole-collect", help="one candidate whole text per task, from an archive")
    collect.add_argument("--kind", required=True, choices=WHOLE_KINDS)
    collect.add_argument("--archive", required=True)
    collect.add_argument("--exclude-tasks")
    collect.add_argument("--out", required=True)
    collect.add_argument("--digest-file", required=True)
    whole_run_p = sub.add_parser("whole-run", help="judge_text every candidate N times, under a call budget")
    whole_run_p.add_argument("--kind", required=True, choices=WHOLE_KINDS)
    whole_run_p.add_argument("--set", required=True)
    whole_run_p.add_argument("--runs", required=True, type=int)
    whole_run_p.add_argument("--max-calls", required=True, type=int)
    whole_run_p.add_argument("--out", required=True)
    whole_run_p.add_argument("--commit")
    whole_run_p.add_argument("--carry-results")
    whole_run_p.add_argument("--carry-set")
    whole_items_p = sub.add_parser("whole-items", help="every stopped real text, plus a seeded sample or an earlier page, to read")
    whole_items_p.add_argument("--kind", required=True, choices=WHOLE_KINDS)
    whole_items_p.add_argument("--set", required=True)
    whole_items_p.add_argument("--results", required=True)
    whole_items_p.add_argument("--passed", type=int)
    whole_items_p.add_argument("--planted", type=int)
    whole_items_p.add_argument("--seed", type=int)
    whole_items_p.add_argument("--carry-items")
    whole_items_p.add_argument("--out", required=True)
    whole_reading_p = sub.add_parser("whole-reading", help="a human's fit/unfit/undecided label per item")
    whole_reading_p.add_argument("--kind", required=True, choices=WHOLE_KINDS)
    whole_reading_p.add_argument("--items", required=True)
    whole_reading_p.add_argument("--answers", required=True)
    whole_reading_p.add_argument("--out", required=True)
    whole_reading_p.add_argument("--digest-file", required=True)
    check = sub.add_parser("check", help="compare a recorded result with thresholds and pins")
    check.add_argument("--kind", required=True, choices=sorted(CHECKS))
    check.add_argument("--results", required=True)
    check.add_argument("--min-found", type=float)
    check.add_argument("--max-flagged", type=float)
    check.add_argument("--min-runs", type=int, default=1)
    check.add_argument("--min-share", type=float)
    check.add_argument("--min-items", type=int)
    check.add_argument("--config-root")
    check.add_argument("--tolerance-chars", type=int)
    check.add_argument("--excess-readings")
    check.add_argument("--min-orders", type=int)
    check.add_argument("--set")
    check.add_argument("--set-digest-file")
    check.add_argument("--commit")
    check.add_argument("--min-label", action="append")
    check.add_argument("--rule-rev")
    check.add_argument("--site-set")
    check.add_argument("--reading")
    check.add_argument("--min-planted", type=int)
    check.add_argument("--min-real", type=int)
    check.add_argument("--min-fit-real", type=int)
    for option in REPLAY_FILES:
        check.add_argument(f"--{option}")
    for option in REPLAY_DRAW:
        check.add_argument(f"--{option}", type=int)
    return parser


COMMANDS = {"run": cmd_run, "check": cmd_check, "sample": cmd_sample, "items": cmd_items,
            "adjudicate": cmd_adjudicate, "whole-collect": cmd_whole_collect, "whole-build": cmd_whole_build,
            "whole-run": cmd_whole_run, "whole-items": cmd_whole_items, "whole-reading": cmd_whole_reading}


def main(argv=None, *, runner=None, out=None) -> int:
    out = out if out is not None else sys.stdout
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args, runner, out)
    except Unmet as exc:
        for line in exc.report:
            print(line, file=out)
        print(f"not met: {exc}", file=out)
        return 1
    except Usage as exc:
        print(f"usage: {exc}", file=sys.stderr)
        return 2
    except (KeyError, TypeError, AttributeError) as exc:
        print(f"usage: unreadable input ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
