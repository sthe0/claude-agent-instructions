"""The adjudicated evaluation of the method-statement judge: `sample`, `run --site-set`, `items`,
`adjudicate` and `check`'s `--min-label`, `--rule-rev` and `--site-set` in method-statement-eval.py.

Every statement here is invented; the judge is a stub runner, and the frozen-file comparison runs in a
temporary git repository the module's REPO_ROOT is pointed at.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentctl import method_statement as M

SCRIPTS = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "adjudicated_eval"
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=t", "-c", "user.email=t@t")
WORD = {"method": "choose the approach", "how-built": "built from parts", "neither": "the owner needs"}
READING = {"method": M.METHOD, "how-built": M.HOW_BUILT, "neither": M.NEITHER}


@pytest.fixture
def ev():
    spec = importlib.util.spec_from_file_location("method_statement_eval", SCRIPTS / "method-statement-eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Sink:
    def __init__(self):
        self.lines: list[str] = []

    def write(self, text):
        self.lines.append(text)

    def flush(self):
        pass

    @property
    def text(self) -> str:
        return "".join(self.lines)


class Judge:
    """A stand-in runner: reads the statement and its site from the prompt; a method statement is read
    as `neither` the first time it is seen and as `method` after, every other one by its word."""

    def __init__(self):
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, argv, timeout=None, stdin=None):
        text = stdin.split("Statement:\n", 1)[1].rstrip("\n")
        site = re.search(r"<<<\n(.*)\n>>>\n", stdin, re.S)
        seen = any(t == text for t, _ in self.calls)
        self.calls.append((text, site.group(1) if site else None))
        label = next(label for label, word in WORD.items() if text.startswith(word))
        verdict = M.NEITHER if label == "method" and not seen else READING[label]
        reply = {"verdict": verdict, "reason": f"read as {verdict}"}
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="", timed_out=False)

    def site_of(self, text: str):
        return next(site for t, site in self.calls if t == text)


def _git(repo: Path, *args) -> str:
    done = subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"change {name}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, ev, monkeypatch):
    root = tmp_path / "repo"
    for name in ev.FROZEN_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("frozen\n", encoding="utf-8")
    (root / "other.txt").write_text("other\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "one")
    monkeypatch.setattr(ev, "REPO_ROOT", root)
    return root


def _rows() -> list[dict]:
    """Eighteen invented orders rows: six of each label over three sources and two sides."""
    rows = []
    for i in range(1, 19):
        label = ("method", "how-built", "neither")[(i - 1) // 6]
        rows.append({"id": f"T-{i:02d}", "source": "abc"[i % 3], "text": f"{WORD[label]} {i:02d}",
                     "label": label, "reason": f"reason {i:02d}", "side": ("customer", "executor")[i % 2],
                     "field": "product"})
    return rows


def _write_lines(path: Path, rows) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _main(ev, argv, runner=None) -> tuple[int, str]:
    sink = Sink()
    code = ev.main([str(a) for a in argv], runner=runner, out=sink)
    return code, sink.text


def _sample(ev, d: Path, n: int, *counts, seed=1, extra=()) -> tuple[int, str]:
    return _main(ev, ["sample", "--kind", "orders", "--set", d / "set.jsonl", "--seed", seed,
                      *[x for c in counts for x in ("--count", c)], *extra,
                      "--out", d / f"sample-{n}.jsonl", "--digest-file", d / "samples.sha256"])


def _part(ev, d: Path, n: int, *counts, judge, agreed=1, seed=1, extra=(), runs=3) -> dict:
    """sample, run with the site set and items for part `n`; the paths of the part."""
    assert _sample(ev, d, n, *counts, seed=seed, extra=extra)[0] == 0
    p = {"sample": d / f"sample-{n}.jsonl", "runs": d / f"runs-{n}.json", "items": d / f"items-{n}.json",
         "answers": d / f"answers-{n}.jsonl", "seed": seed}
    assert _main(ev, ["run", "--kind", "orders", "--set", p["sample"], "--site-set", d / "set.jsonl",
                      "--runs", runs, "--out", p["runs"]], judge)[0] == 0
    assert _main(ev, ["items", "--kind", "orders", "--sample", p["sample"], "--runs", p["runs"],
                      "--site-set", d / "set.jsonl", "--agreed", agreed, "--seed", seed, "--out", p["items"]])[0] == 0
    return p


def _tasks(p) -> list[dict]:
    return json.loads(p["items"].read_text(encoding="utf-8"))["tasks"]


def _answer(p, choose=lambda task: (task["label"], "")) -> None:
    sha = _sha(p["items"])
    rows = []
    for task in _tasks(p):
        label, comment = choose(task)
        rows.append({"item_id": task["id"], "rater": "t", "label": label, "comment": comment, "items_sha256": sha})
    _write_lines(p["answers"], rows)


def _adjudicate_argv(d: Path, parts, *, agreed=1, min_runs=3, site_set=None, rule_rev=None) -> list:
    argv = ["adjudicate", "--kind", "orders"]
    for p in parts:
        argv += ["--sample", p["sample"], "--runs", p["runs"], "--items", p["items"], "--answers", p["answers"]]
    argv += [x for p in parts for x in ("--seed", p["seed"])]
    return argv + ["--agreed", agreed, "--min-runs", min_runs, "--site-set", site_set or d / "set.jsonl",
                   "--rule-rev", rule_rev or d / "rule-rev.txt", "--samples-digest-file", d / "samples.sha256",
                   "--out-set", d / "adjudicated.jsonl", "--out-results", d / "adjudicated-results.json",
                   "--set-digest-file", d / "sets.sha256"]


@pytest.fixture
def work(tmp_path, repo):
    d = tmp_path / "work"
    d.mkdir()
    _write_lines(d / "set.jsonl", _rows())
    (d / "rule-rev.txt").write_text(_git(repo, "rev-parse", "HEAD") + "\n", encoding="utf-8")
    return d


def _check(ev, results, *extra) -> tuple[int, str]:
    return _main(ev, ["check", "--kind", "orders", "--results", results, "--min-found", "0",
                      "--max-flagged", "1", "--min-runs", "1", *extra])


# --- sample ------------------------------------------------------------------------------------------


def test_sample_is_deterministic_and_verifies(ev, work):
    counts = ("method=2", "how-built=2", "neither=3")
    assert _sample(ev, work, 1, *counts)[0] == 0
    drawn = (work / "sample-1.jsonl").read_text(encoding="utf-8")
    other = work / "again"
    other.mkdir()
    _write_lines(other / "set.jsonl", _rows())
    assert _sample(ev, other, 1, *counts)[0] == 0
    assert (other / "sample-1.jsonl").read_text(encoding="utf-8") == drawn

    rows = _lines(work / "sample-1.jsonl")
    assert sorted(r["label"] for r in rows) == ["how-built"] * 2 + ["method"] * 2 + ["neither"] * 3
    assert len({r["source"] for r in rows if r["label"] == "method"}) == 2
    assert (work / "samples.sha256").read_text(encoding="utf-8") == f"{_sha(work / 'sample-1.jsonl')}  sample-1.jsonl\n"

    before = sorted(p.name for p in work.iterdir())
    verify = ["sample", "--kind", "orders", "--set", work / "set.jsonl", "--seed", 1,
              *[x for c in counts for x in ("--count", c)], "--verify", work / "sample-1.jsonl"]
    assert _main(ev, verify)[0] == 0
    assert sorted(p.name for p in work.iterdir()) == before
    assert _main(ev, [*verify[:6], 2, *verify[7:]])[0] == 1
    _write_lines(work / "edited.jsonl", rows[1:])
    assert _main(ev, [*verify[:-1], work / "edited.jsonl"])[0] == 1


def test_sample_refuses_second_draw(ev, work):
    assert _sample(ev, work, 1, "method=2")[0] == 0
    drawn = (work / "sample-1.jsonl").read_bytes()
    code, text = _sample(ev, work, 1, "method=2", seed=7)
    assert code == 1 and "drawn once" in text
    assert (work / "sample-1.jsonl").read_bytes() == drawn
    assert len((work / "samples.sha256").read_text(encoding="utf-8").splitlines()) == 1


def test_sample_leaves_out_excluded_ids(ev, work):
    assert _sample(ev, work, 1, "method=2")[0] == 0
    first = {r["id"] for r in _lines(work / "sample-1.jsonl")}
    method_ids = [r["id"] for r in _rows() if r["label"] == "method"]
    excluded = [i for i in method_ids if i not in first][:2]
    (work / "exclude.txt").write_text("\n".join(excluded) + "\n", encoding="utf-8")
    extra = ("--exclude", work / "exclude.txt", "--exclude-sample", work / "sample-1.jsonl")

    assert _sample(ev, work, 2, "method=2", extra=extra)[0] == 0
    assert {r["id"] for r in _lines(work / "sample-2.jsonl")} == set(method_ids) - first - set(excluded)
    code, text = _sample(ev, work, 3, "method=3", extra=extra)
    assert code == 1 and "fewer than 3" in text


# --- run with the site text ----------------------------------------------------------------------------


def test_run_site_text_follows_site_key(ev, work):
    orders = _rows()[:6]
    _write_lines(work / "orders.jsonl", orders)
    judge = Judge()
    assert _main(ev, ["run", "--kind", "orders", "--set", work / "orders.jsonl", "--site-set", work / "set.jsonl",
                      "--runs", 1, "--out", work / "r.json"], judge)[0] == 0
    for row in orders:
        expected = [r["text"] for r in _rows()
                    if r["source"] == row["source"] and r["side"] == row["side"] and r["id"] != row["id"]]
        assert judge.site_of(row["text"]) == "\n\n".join(expected)
    recorded = json.loads((work / "r.json").read_text(encoding="utf-8"))
    assert recorded["site_set_sha256"] == _sha(work / "set.jsonl") and recorded["frozen_changed"] is False
    assert recorded["results"][0]["reasons"] == ["read as neither"]

    def brief(i, field, label="neither"):
        return {"id": f"B-{i}", "source": "s", "text": f"{WORD[label]} b{i}", "label": label, "reason": "r",
                "side": "", "field": field, "kind": "brief"}

    briefs = [brief(1, "stage 1 result"), brief(2, "stage 1 method", "method"), brief(3, "stage 1 done criterion"),
              brief(4, "stage 2 result"), brief(5, "brief"), brief(6, "stage 1 result")]
    briefs[5]["source"] = "t"
    _write_lines(work / "briefs.jsonl", briefs)
    judge = Judge()
    assert _main(ev, ["run", "--kind", "stage-briefs", "--set", work / "briefs.jsonl",
                      "--site-set", work / "briefs.jsonl", "--runs", 1, "--out", work / "b.json"], judge)[0] == 0
    text = {b["id"]: b["text"] for b in briefs}
    assert judge.site_of(text["B-1"]) == text["B-3"]
    assert judge.site_of(text["B-2"]) == "\n\n".join([text["B-1"], text["B-3"]])
    assert judge.site_of(text["B-5"]) == "\n\n".join(text[i] for i in ("B-1", "B-2", "B-3", "B-4"))
    assert judge.site_of(text["B-6"]) is None

    judge = Judge()
    assert _main(ev, ["run", "--kind", "orders", "--set", work / "orders.jsonl", "--runs", 1,
                      "--out", work / "alone.json"], judge)[0] == 0
    assert {site for _, site in judge.calls} == {None}
    assert "site_set_sha256" not in json.loads((work / "alone.json").read_text(encoding="utf-8"))

    (ev.REPO_ROOT / ev.FROZEN_FILES[0]).write_text("changed\n", encoding="utf-8")
    assert _main(ev, ["run", "--kind", "orders", "--set", work / "orders.jsonl", "--runs", 1,
                      "--out", work / "dirty.json"], Judge())[0] == 0
    assert json.loads((work / "dirty.json").read_text(encoding="utf-8"))["frozen_changed"] is True


# --- items -----------------------------------------------------------------------------------------------


def test_items_mix_agreed_with_disagreements(ev, work):
    p = _part(ev, work, 1, "method=2", "how-built=2", "neither=3", judge=Judge(), agreed=3)
    tasks = _tasks(p)
    sample = {r["id"]: r for r in _lines(p["sample"])}
    disagreed = {i for i, r in sample.items() if r["label"] == "method"}
    assert len(tasks) == 2 + 3 and disagreed <= {t["id"] for t in tasks}
    assert all(set(t) == {"id", "text", "site", "label", "reason", "readings"} for t in tasks)
    task = tasks[0]
    assert task["text"] == sample[task["id"]]["text"] and task["reason"] == sample[task["id"]]["reason"]
    assert task["site"] and len(task["readings"]) == 3 and set(task["readings"][0]) == {"verdict", "explanation"}

    again = work / "items-again.json"
    argv = ["items", "--kind", "orders", "--sample", p["sample"], "--runs", p["runs"], "--site-set",
            work / "set.jsonl", "--agreed", 3, "--seed", 1, "--out", again]
    assert _main(ev, argv)[0] == 0 and again.read_bytes() == p["items"].read_bytes()
    _write_lines(work / "other-site.jsonl", _rows()[:3])
    code, text = _main(ev, [*argv[:8], work / "other-site.jsonl", *argv[9:]])
    assert code == 1 and "site set" in text


def test_items_agreed_draw_and_order_follow_the_seed(ev, work):
    p = _part(ev, work, 1, "method=2", "how-built=2", "neither=3", judge=Judge(), agreed=3)
    disagreed = {r["id"] for r in _lines(p["sample"]) if r["label"] == "method"}
    agreed_draws, disagreements_lead = set(), []
    for seed in range(1, 7):
        out = work / f"items-seed-{seed}.json"
        assert _main(ev, ["items", "--kind", "orders", "--sample", p["sample"], "--runs", p["runs"], "--site-set",
                          work / "set.jsonl", "--agreed", 3, "--seed", seed, "--out", out])[0] == 0
        ids = [t["id"] for t in json.loads(out.read_text(encoding="utf-8"))["tasks"]]
        assert disagreed <= set(ids) and len(ids) == 5
        agreed_draws.add(frozenset(ids) - disagreed)
        disagreements_lead.append(set(ids[:2]) == disagreed)

    assert len(agreed_draws) > 1  # which agreed statements are read depends on the seed
    assert not all(disagreements_lead)  # the order does not put the disagreements first


def test_sample_spreads_a_label_over_sources(ev, work):
    rows = [{"id": f"S-{i}", "source": "b" if i == 6 else "a", "text": f"{WORD['method']} {i}", "label": "method",
             "reason": "r", "side": "customer", "field": "product"} for i in range(1, 7)]
    for seed in range(1, 6):
        d = work / f"skewed-{seed}"
        d.mkdir()
        _write_lines(d / "set.jsonl", rows)
        assert _sample(ev, d, 1, "method=2", seed=seed)[0] == 0
        assert {r["source"] for r in _lines(d / "sample-1.jsonl")} == {"a", "b"}


# --- adjudicate --------------------------------------------------------------------------------------


def _relabel_first_method(tasks):
    """An answer chooser: of the method tasks, the first is answered how-built, the second undecided."""
    methods = [t["id"] for t in tasks if t["label"] == "method"]

    def choose(task):
        if task["id"] == methods[0]:
            return "how-built", "it names how the part is made"
        if task["id"] == methods[1]:
            return "undecided", ""
        return task["label"], ""
    return choose


def test_adjudicate_writes_set_result_and_digest_line(ev, work):
    p = _part(ev, work, 1, "method=3", "how-built=2", "neither=3", judge=Judge(), agreed=1)
    choose = _relabel_first_method(_tasks(p))
    _answer(p, choose)
    code, text = _main(ev, _adjudicate_argv(work, [p]))
    assert code == 0, text

    out_set = {r["id"]: r for r in _lines(work / "adjudicated.jsonl")}
    answers = {a["item_id"]: a for a in _lines(p["answers"])}
    for row in _lines(p["sample"]):
        assert row["id"] in out_set or answers[row["id"]]["label"] == "undecided"
    relabelled = next(i for i, a in answers.items() if a["label"] == "how-built" and a["comment"])
    assert out_set[relabelled]["label"] == "how-built" and out_set[relabelled]["reason"] == "it names how the part is made"
    assert set(next(iter(out_set.values()))) == {"id", "source", "text", "label", "reason", "side", "field"}
    assert (work / "sets.sha256").read_text(encoding="utf-8") == f"{_sha(work / 'adjudicated.jsonl')}  adjudicated.jsonl\n"
    assert "relabelled: 1" in text and "left out (undecided): 1" in text and "accepted on agreement unread: 4" in text

    result = json.loads((work / "adjudicated-results.json").read_text(encoding="utf-8"))
    assert result["commit"] == _git(ev.REPO_ROOT, "rev-parse", "HEAD") and len(result["commits"]) == 1
    assert {r["id"] for r in result["results"]} == set(out_set)
    assert _check(ev, work / "adjudicated-results.json", "--set", work / "adjudicated.jsonl",
                  "--set-digest-file", work / "sets.sha256", "--site-set", work / "set.jsonl",
                  "--rule-rev", work / "rule-rev.txt", "--min-label", "how_built=3")[0] == 0


def test_adjudicate_replaces_own_digest_line_keeps_others(ev, work):
    p = _part(ev, work, 1, "method=2", "how-built=1", "neither=1", judge=Judge())
    _answer(p)
    (work / "sets.sha256").write_text(f"{'a' * 64}  other.jsonl\n{'b' * 64}  adjudicated.jsonl\n", encoding="utf-8")
    assert _main(ev, _adjudicate_argv(work, [p]))[0] == 0
    assert _main(ev, _adjudicate_argv(work, [p]))[0] == 0
    assert (work / "sets.sha256").read_text(encoding="utf-8") == (
        f"{'a' * 64}  other.jsonl\n{_sha(work / 'adjudicated.jsonl')}  adjudicated.jsonl\n")


def test_adjudicate_merges_two_parts(ev, work):
    judge = Judge()
    first = _part(ev, work, 1, "method=2", "how-built=1", "neither=1", judge=judge)
    second = _part(ev, work, 2, "method=2", "neither=2", judge=judge, seed=5,
                   extra=("--exclude-sample", work / "sample-1.jsonl"))
    _answer(first)
    _answer(second)
    code, text = _main(ev, _adjudicate_argv(work, [first, second]))
    assert code == 0, text
    ids = [r["id"] for r in _lines(work / "adjudicated.jsonl")]
    assert ids == [r["id"] for r in _lines(first["sample"])] + [r["id"] for r in _lines(second["sample"])]
    assert len(set(ids)) == 8

    code, text = _main(ev, _adjudicate_argv(work, [first, first]))
    assert code == 1 and "two parts" in text


def test_adjudicate_reports_agreed_read_differences(ev, work):
    p = _part(ev, work, 1, "method=1", "how-built=2", "neither=2", judge=Judge(), agreed=2)
    agreed = [t["id"] for t in _tasks(p) if t["label"] != "method"]

    def choose(task):
        return ("method", "") if task["id"] == agreed[0] else (task["label"], "")
    _answer(p, choose)
    code, text = _main(ev, _adjudicate_argv(work, [p], agreed=2))
    assert code == 0, text
    assert "agreed statements read: 2, of them differed: 1" in text
    assert "accepted on agreement unread: 2" in text


def test_adjudicate_refusals(ev, work):
    judge = Judge()
    p = _part(ev, work, 1, "method=2", "how-built=1", "neither=1", judge=judge)
    _answer(p)
    rows = _lines(p["answers"])
    outputs = [work / "adjudicated.jsonl", work / "adjudicated-results.json", work / "sets.sha256"]

    def refused(argv, reason):
        code, text = _main(ev, argv)
        assert code == 1 and reason in text, text
        assert not any(path.exists() for path in outputs)

    def with_answers(changed):
        path = work / "answers-x.jsonl"
        _write_lines(path, changed)
        return {**p, "answers": path}

    refused(_adjudicate_argv(work, [with_answers([{**rows[0], "items_sha256": "0" * 64}, *rows[1:]])]),
            "another task file")
    refused(_adjudicate_argv(work, [with_answers(rows[1:])]), "no answer to")
    refused(_adjudicate_argv(work, [with_answers([{**rows[0], "label": "maybe"}, *rows[1:]])]), "not one of")
    (work / "no-samples.sha256").write_text(f"{'c' * 64}  sample-1.jsonl\n", encoding="utf-8")
    argv = _adjudicate_argv(work, [p])
    refused([*argv[:-7], work / "no-samples.sha256", *argv[-6:]], "is not listed")
    refused(_adjudicate_argv(work, [p], min_runs=4), "fewer than 4 readings")
    _write_lines(work / "other-site.jsonl", _rows()[:3])
    refused(_adjudicate_argv(work, [p], site_set=work / "other-site.jsonl"), "site set")
    runs = json.loads(p["runs"].read_text(encoding="utf-8"))
    del runs["site_set_sha256"]
    (work / "runs-nosite.json").write_text(json.dumps(runs), encoding="utf-8")
    refused(_adjudicate_argv(work, [{**p, "runs": work / "runs-nosite.json"}]), "site set none")
    tasks = _tasks(p)
    (work / "items-x.json").write_text(json.dumps({"tasks": tasks[::-1]}, indent=2) + "\n",
                                       encoding="utf-8")
    refused(_adjudicate_argv(work, [{**p, "items": work / "items-x.json"}]), "is not the task file")
    refused(_adjudicate_argv(work, [p, p, p]), "3 parts")

    (ev.REPO_ROOT / ev.FROZEN_FILES[1]).write_text("changed\n", encoding="utf-8")
    assert _main(ev, ["run", "--kind", "orders", "--set", p["sample"], "--site-set", work / "set.jsonl",
                      "--runs", 3, "--out", work / "runs-dirty.json"], judge)[0] == 0
    refused(_adjudicate_argv(work, [{**p, "runs": work / "runs-dirty.json"}]), "frozen file changed")

    later = _commit(ev.REPO_ROOT, ev.FROZEN_FILES[1], "changed\n")
    (work / "rule-later.txt").write_text(later + "\n", encoding="utf-8")
    refused(_adjudicate_argv(work, [p], rule_rev=work / "rule-later.txt"), "frozen files differ")
    assert _main(ev, _adjudicate_argv(work, [p]))[0] == 0


# --- check -------------------------------------------------------------------------------------------


def _fixture_args(*extra) -> list:
    return ["--set", FIXTURE / "set.jsonl", "--set-digest-file", FIXTURE / "sets.sha256", *extra]


def test_check_min_label_red_and_green(ev):
    results = FIXTURE / "results.json"
    assert _check(ev,results, *_fixture_args("--min-label", "method=1", "--min-label", "how-built=1"))[0] == 0
    assert _check(ev,results, *_fixture_args("--min-label", "how_built=1"))[0] == 0
    code, text = _check(ev,results, *_fixture_args("--min-label", "how-built=2"))
    assert code == 1 and "labelled how_built, fewer than 2" in text
    assert _check(ev,results, "--min-label", "neither=1")[0] == 0
    assert _check(ev,results, "--min-label", "neither=2")[0] == 1
    assert _check(ev,results, "--min-label", "neither=1", "--min-label", "neither=1")[0] == 2


def test_fixture_check_min_label(ev):
    """The plan's negative control, run with its exact options: only the --min-label clause decides."""
    base = ["check", "--kind", "orders", "--results", FIXTURE / "results.json", "--set", FIXTURE / "set.jsonl",
            "--set-digest-file", FIXTURE / "sets.sha256", "--min-found", "0", "--max-flagged", "1", "--min-runs", "1"]
    assert _main(ev, [*base, "--min-label", "method=1"])[0] == 0
    code, text = _main(ev, [*base, "--min-label", "method=99"])
    assert code == 1 and "labelled method, fewer than 99" in text


def _recorded(tmp_path, **fields) -> Path:
    data = {**json.loads((FIXTURE / "results.json").read_text(encoding="utf-8")), **fields}
    path = tmp_path / "recorded.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_check_rule_rev_red_and_green(ev, repo, tmp_path):
    first = _git(repo, "rev-parse", "HEAD")
    recorded = _recorded(tmp_path, commits=[first])
    rev = tmp_path / "rule-rev.txt"

    def check_at(commit, results=recorded):
        rev.write_text(commit + "\n", encoding="utf-8")
        return _check(ev,results, "--rule-rev", rev)

    assert check_at(first)[0] == 0
    assert check_at(_commit(repo, "other.txt", "changed\n"))[0] == 0
    code, text = check_at(_commit(repo, ev.FROZEN_FILES[2], "changed\n"))
    assert code == 1 and "frozen files" in text
    assert check_at(first, _recorded(tmp_path))[0] == 1
    assert check_at(first, _recorded(tmp_path, commit="0" * 40))[0] == 1


def test_check_site_set_red_and_green(ev, tmp_path):
    site = _write_lines(tmp_path / "site.jsonl", _rows())
    other = _write_lines(tmp_path / "other.jsonl", _rows()[:3])
    assert _check(ev,_recorded(tmp_path, site_set_sha256=_sha(site)), "--site-set", site)[0] == 0
    code, text = _check(ev,_recorded(tmp_path, site_set_sha256=_sha(site)), "--site-set", other)
    assert code == 1 and "site set" in text
    assert _check(ev,_recorded(tmp_path), "--site-set", site)[0] == 1


# --- the whole chain -------------------------------------------------------------------------------


def test_pipeline_in_stage_14_spellings(ev, work, monkeypatch):
    """sample, run, items, answers, adjudicate and check in stage 14's spellings, run from the working
    directory with relative names, then a top-up part; both digest files pass `sha256sum -c`."""
    monkeypatch.chdir(work)
    judge = Judge()

    def chain(n, seed, *sample_extra):
        assert ev.main(["sample", "--kind", "orders", "--set", "set.jsonl", "--seed", seed, "--count", "method=2",
                        "--count", "how-built=1", "--count", "neither=2", *sample_extra,
                        "--out", f"sample-{n}.jsonl", "--digest-file", "samples.sha256"], out=Sink()) == 0
        assert ev.main(["run", "--kind", "orders", "--set", f"sample-{n}.jsonl", "--site-set", "set.jsonl",
                        "--runs", "3", "--out", f"runs-{n}.json"], runner=judge, out=Sink()) == 0
        assert ev.main(["items", "--kind", "orders", "--sample", f"sample-{n}.jsonl", "--runs", f"runs-{n}.json",
                        "--site-set", "set.jsonl", "--agreed", "1", "--seed", seed,
                        "--out", f"items-{n}.json"], out=Sink()) == 0
        _answer({"items": Path(f"items-{n}.json"), "answers": Path(f"answers-{n}.jsonl")})
        return ["--sample", f"sample-{n}.jsonl", "--runs", f"runs-{n}.json", "--items", f"items-{n}.json",
                "--answers", f"answers-{n}.jsonl"]

    def adjudicate_and_check(parts, seeds):
        tail = ["--agreed", "1", *[x for s in seeds for x in ("--seed", s)], "--min-runs", "3",
                "--site-set", "set.jsonl", "--rule-rev", "rule-rev.txt", "--samples-digest-file", "samples.sha256",
                "--out-set", "adjudicated.jsonl", "--out-results", "adjudicated-results.json",
                "--set-digest-file", "sets.sha256"]
        assert ev.main(["adjudicate", "--kind", "orders", *[x for p in parts for x in p], *tail], out=Sink()) == 0
        sink = Sink()
        code = ev.main(["check", "--kind", "orders", "--results", "adjudicated-results.json",
                        "--set", "adjudicated.jsonl", "--set-digest-file", "sets.sha256", "--min-found", "0",
                        "--max-flagged", "1", "--min-runs", "3", "--min-label", "method=2",
                        "--min-label", "how-built=1", "--rule-rev", "rule-rev.txt", "--site-set", "set.jsonl"],
                       out=sink)
        assert code == 0, sink.text
        for digest_file in ("samples.sha256", "sets.sha256"):
            done = subprocess.run(["sha256sum", "-c", digest_file], cwd=work, capture_output=True, text=True)
            assert done.returncode == 0, done.stdout + done.stderr

    first = chain(1, "1")
    adjudicate_and_check([first], ["1"])
    top_up = chain(2, "2", "--exclude-sample", "sample-1.jsonl")
    adjudicate_and_check([first, top_up], ["1", "2"])
    assert len(_lines("adjudicated.jsonl")) == 10
    assert len((work / "samples.sha256").read_text(encoding="utf-8").splitlines()) == 2
    assert len((work / "sets.sha256").read_text(encoding="utf-8").splitlines()) == 1
