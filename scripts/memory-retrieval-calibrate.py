#!/usr/bin/env python3
"""Derive the memory-retrieval hook's cutoff (MIN_SCORE) and body prefix from the memory corpus.

Difficulty removed: BM25F scores are unbounded, so a cutoff means something only against a
measured score distribution, and that distribution shifts as the corpus grows. This script
re-derives the cutoff from the repo's own memory-global/leaves/ and records it in
docs/operations/memory-retrieval-calibration.json, which the hook's test pins to the hook.

Sample: leave-one-out over the corpus. Each `### ` context block under `## Contexts` of an
experience leaf is a query whose target is the leaf it belongs to, scored against the corpus
with that block removed from the target. A pair is a hit when the target is in the top 3.
For prefix selection also score short, manually labelled EN/RU questions. Weight the
two samples equally so a large number of near-verbatim cases cannot hide regressions
on task queries. Both are calibration samples, never an estimate of live recall.
No session transcript is read (private prompt text) and no query text is written to the
output (the repo is public): only counts and scores are recorded.

Usage:
  python3 scripts/memory-retrieval-calibrate.py            # measure, write the JSON
  python3 scripts/memory-retrieval-calibrate.py --no-write # measure and print only

Exit: 0 recorded/printed; 2 no feasible cutoff or too few pairs (nothing written);
3 the hook's MIN_SCORE / BODY_PREFIX_CHARS differ from the measured ones (nothing written;
set them to the printed values and re-run).
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))
from lib import bm25f  # noqa: E402

LEAVES_ROOT = REPO_ROOT / "memory-global" / "leaves"
OUT_PATH = REPO_ROOT / "docs" / "operations" / "memory-retrieval-calibration.json"
HOOK_PATH = SCRIPTS_DIR / "hook-memory-retrieval.py"

SAMPLE_SOURCE = "memory-corpus-leave-one-out"
MIN_PAIRS = 20  # below this a recall figure is anecdote, not a measurement
TOP_K = 3
RECALL_TOLERANCE = 0.05  # the largest recall loss the cutoff may buy in exchange for suppressing noise
CALIBRATION_QUERY_TERMS = 10  # assumption: a one-sentence prompt carries about this many content words
QUERY_TERM_SENSITIVITY = (5, 10, 25)
PREFIX_CANDIDATES = (500, 1000, 2000, 4000, 8000)
PREFIX_RECALL_SLACK = 0.01  # prefer a smaller prefix when the balanced scores are close
LATENCY_RUNS = 15
LATENCY_PROMPT = "how should the retrieval hook rank candidate leaves for this prompt"

# Synthetic off-topic prompts written for this script; none is a real user prompt.
NEGATIVE_PROMPTS = (
    "please format this table as csv with a header row",
    "rename the variable in that loop to something clearer",
    "what is the capital city of australia and its population",
    "write a haiku about autumn rain on a quiet street",
    "convert this temperature from fahrenheit to celsius for me",
    "translate the following paragraph into french please",
    "give me a recipe for banana bread without eggs",
    "how many days are there between march and september",
    "sort these names alphabetically and remove the duplicates",
    "summarize this article about volcanoes in three sentences",
    "explain how photosynthesis works to a ten year old",
    "suggest a good name for a small bakery on the corner",
    "i would like you to write a short story about a lighthouse keeper who finds a message "
    "in a bottle during a storm and decides to sail across the ocean to deliver it",
    "draw up a weekly meal plan for a family of four with vegetarian dinners and cheap "
    "lunches that can be packed for school and work",
    # Synthetic Russian controls cover the same broad subjects as the English set.
    "оформи таблицу как csv и добавь строку заголовков",
    "дай переменной внутри цикла более понятное имя",
    "какой город является столицей Австралии и сколько в нем жителей",
    "напиши стихотворение про осенний дождь на тихой улице",
    "переведи температуру из градусов Фаренгейта в градусы Цельсия",
    "переведи следующий абзац на французский язык",
    "подскажи рецепт бананового хлеба без яиц",
    "посчитай сколько дней между мартом и сентябрем",
    "упорядочи имена по алфавиту и убери дубли",
    "перескажи статью об извержении вулкана за три предложения",
    "объясни ребенку как работает фотосинтез",
    "придумай название для небольшой пекарни у дома",
    "сочини рассказ про смотрителя маяка и записку в бутылке после шторма",
    "составь план питания на неделю для семьи с двумя детьми и обедами в школу",
)

# Synthetic controls from the memory audit. These use the hook's live term cap
# and represent short tasks whose wording differs from the incident narrative.
SHORT_TASKS = (
    ("topo-driver-clobbers-pair-records",
     "How do I review an order draft before plan agreement?",
     "Как проверить черновик заказа до согласования плана?"),
    ("plan-control-criterion-hygiene",
     "How do I write a verifiable stage control criterion for a plan?",
     "Как написать проверяемый критерий для этапа плана?"),
    ("verify-final-serialized-for-tree-mutating-checks",
     "How can I avoid races when final checks mutate the tree?",
     "Финальные проверки меняют файлы, как избежать гонки?"),
    ("long-job-monitoring",
     "How should I monitor a long running job and report completion?",
     "Как дождаться долгой задачи и сообщить о завершении?"),
    ("autocompact-threshold-policy",
     "How should I set the autocompact threshold for context?",
     "Как настроить порог автоматического сжатия контекста?"),
    ("spawning-specialists",
     "How do I spawn a developer specialist for the next stage?",
     "Как запустить разработчика для следующего этапа?"),
    ("tracker-write-token",
     "Why can I read a tracker issue but get denied on write?",
     "Почему чтение задачи проходит, а запись в трекер запрещена?"),
    ("memory-hierarchy",
     "When should I split an oversized memory index?",
     "Когда стоит разделить большой индекс памяти?"),
    ("inline-class",
     "Can I handle a small change inline in this conversation?",
     "Можно ли выполнить небольшое изменение прямо в диалоге?"),
    ("landing-discipline",
     "When should I land a branch before final verification?",
     "Когда нужно влить ветку перед финальной проверкой?"),
    ("remote-sudo-access-paths",
     "How do I check remote sudo access without expanding permissions?",
     "Как проверить права на удалённом сервере без их расширения?"),
    ("memory-temporal-frontmatter",
     "What is the last verified date of a memory leaf?",
     "Как проверить дату последней проверки листа памяти?"),
)

BIAS_NOTE = (
    "Context blocks share vocabulary with their leaves. Short tasks are manually labelled "
    "calibration examples. These scores do not estimate live recall or quota savings."
)


def load_hook():
    spec = importlib.util.spec_from_file_location("hook_memory_retrieval", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def context_blocks(text: str) -> list[str]:
    """The full text of every `### ` block under the `## Contexts` heading."""
    blocks = []
    in_contexts = False
    current: list[str] | None = None
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            in_contexts = line.strip().lower() == "## contexts"
            if current is not None:
                blocks.append("".join(current))
                current = None
        elif line.startswith("### ") and in_contexts:
            if current is not None:
                blocks.append("".join(current))
            current = [line]
        elif current is not None:
            current.append(line)
    if current is not None:
        blocks.append("".join(current))
    return blocks


def positive_pairs(corpus_paths: list[str], texts: dict, hook, n_terms: int) -> list:
    """(target index, query terms, target text with the block removed)."""
    index = {path: idx for idx, path in enumerate(corpus_paths)}
    experience = os.path.realpath(LEAVES_ROOT / "experience") + os.sep
    pairs = []
    for path in corpus_paths:
        if not path.startswith(experience):
            continue
        text = texts[path]
        for block in context_blocks(text):
            body = block.partition("\n")[2]
            terms = hook.query_terms(body)[:n_terms]
            if len(terms) < hook.MIN_QUERY_TOKENS:
                continue
            pairs.append((index[path], terms, text.replace(block, "", 1)))
    return pairs


def hit_scores(pairs, corpus_paths, texts, hook, prefix: int) -> list:
    """Per pair: the target's score when it is in the top K, else None."""
    docs = [hook.build_leaf(texts[path], path, prefix).doc for path in corpus_paths]
    out = []
    for target, terms, stripped in pairs:
        trial = list(docs)
        trial[target] = hook.build_leaf(stripped, corpus_paths[target], prefix).doc
        scores = bm25f.bm25f_scores(terms, trial)
        better = sum(1 for idx, score in enumerate(scores)
                     if score > scores[target] or (score == scores[target] and idx < target))
        out.append(scores[target] if scores[target] > 0 and better < TOP_K else None)
    return out


def negative_top_scores(corpus_paths, texts, hook, prefix: int) -> list:
    docs = [hook.build_leaf(texts[path], path, prefix).doc for path in corpus_paths]
    out = []
    for prompt in NEGATIVE_PROMPTS:
        terms = hook.query_terms(prompt)
        assert len(terms) >= hook.MIN_QUERY_TOKENS, "negative prompt would never reach the scorer"
        out.append(max(bm25f.bm25f_scores(terms, docs)))
    return out


def recall(scores: list, cutoff: float = 0.0) -> float:
    return sum(1 for s in scores if s is not None and s >= cutoff) / len(scores)


def short_recall(corpus_paths, texts, hook, prefix, cutoff):
    corpus = [hook.build_leaf(texts[p], p, prefix) for p in corpus_paths]
    stems = {Path(p).stem for p in corpus_paths}
    missing = sorted(set(target for target, *_ in SHORT_TASKS) - stems)
    if missing:
        raise ValueError(f"missing short-task targets: {missing}")
    hits = {"en": 0, "ru": 0}
    for target, en, ru in SHORT_TASKS:
        for lang, prompt in (("en", en), ("ru", ru)):
            terms = hook.query_terms(prompt)
            if len(terms) >= hook.MIN_QUERY_TOKENS:
                results = hook.rank(terms, corpus, min_score=cutoff, top_k=TOP_K)
                hits[lang] += any(Path(leaf.path).stem == target for leaf, _ in results)
    return {lang: n / len(SHORT_TASKS) for lang, n in hits.items()}


def balanced_recall(row):
    short = (row["short_en"] + row["short_ru"]) / 2
    return (row["recall_with_cutoff"] + short) / 2


def choose_prefix(feasible):
    best = max(map(balanced_recall, feasible))
    return min((r for r in feasible if balanced_recall(r) >= best - PREFIX_RECALL_SLACK),
               key=lambda r: r["body_prefix_chars"])


def select_cutoff(scores: list, negative_max: float) -> dict:
    """Largest cutoff (floored to 0.01) keeping recall within RECALL_TOLERANCE of the
    no-cutoff recall; feasible only when it also lies above every negative's top score."""
    hits = sorted((s for s in scores if s is not None), reverse=True)
    need = math.ceil((recall(scores) - RECALL_TOLERANCE) * len(scores) - 1e-9)
    ceiling = hits[need - 1] if need >= 1 and hits else 0.0
    cutoff = math.floor(ceiling * 100) / 100
    return {
        "recall_no_cutoff": recall(scores),
        "recall_ceiling_score": ceiling,
        "cutoff": cutoff,
        "recall_with_cutoff": recall(scores, cutoff),
        "negative_max_score": negative_max,
        "feasible": cutoff > negative_max,
    }


def latency_ms(hook, runs: int) -> dict:
    payload = json.dumps({"prompt": LATENCY_PROMPT, "session_id": "calibration"})
    samples = []
    with tempfile.TemporaryDirectory() as state:
        env = {k: v for k, v in os.environ.items() if k != hook.JUDGE_CHILD_ENV_VAR}
        env[hook.GLOBAL_ROOT_ENV] = str(LEAVES_ROOT)
        env[hook.STATE_DIR_ENV] = state
        for run in range(runs):
            Path(state, "calibration.json").unlink(missing_ok=True)
            start = time.perf_counter()
            subprocess.run([sys.executable, str(HOOK_PATH)], input=payload, text=True,
                           capture_output=True, env=env, check=True)
            samples.append((time.perf_counter() - start) * 1000)
    samples.sort()
    pick = lambda q: round(samples[min(len(samples) - 1, round(q * (len(samples) - 1)))], 1)
    return {"p50": pick(0.5), "p95": pick(0.95), "runs": runs}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--no-write", action="store_true", help="measure and print, do not write the JSON")
    parser.add_argument("--verbose", action="store_true", help="print per-negative top scores and hit-score quartiles")
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--runs", type=int, default=LATENCY_RUNS, help="fresh-process latency runs")
    args = parser.parse_args()

    hook = load_hook()
    paths = [os.path.realpath(p) for p in hook.leaf_paths(Path(os.path.realpath(LEAVES_ROOT)))]
    texts = {p: Path(p).read_text(encoding="utf-8", errors="replace") for p in paths}

    sweep = []
    pairs = positive_pairs(paths, texts, hook, CALIBRATION_QUERY_TERMS)
    for prefix in PREFIX_CANDIDATES:
        scores = hit_scores(pairs, paths, texts, hook, prefix)
        negatives = negative_top_scores(paths, texts, hook, prefix)
        if args.verbose:
            hits = sorted(s for s in scores if s is not None)
            quartiles = [round(hits[int(q * (len(hits) - 1))], 2) for q in (0, 0.25, 0.5, 0.75, 1)]
            print(f"  hit score quartiles {quartiles}")
            for prompt, top in zip(NEGATIVE_PROMPTS, negatives):
                print(f"  neg {top:6.3f}  terms={len(hook.query_terms(prompt)):>2}  {prompt[:50]}")
        row = {"body_prefix_chars": prefix, "n_pairs": len(pairs), **select_cutoff(scores, max(negatives))}
        short = short_recall(paths, texts, hook, prefix, row["cutoff"])
        row.update(short_en=short["en"], short_ru=short["ru"])
        row["balanced_recall"] = balanced_recall(row)
        sweep.append(row)
        print(f"prefix={prefix:>5} pairs={len(pairs)} recall_all={sweep[-1]['recall_no_cutoff']:.3f} "
              f"ceiling={sweep[-1]['recall_ceiling_score']:.3f} cutoff={sweep[-1]['cutoff']:.2f} "
              f"neg_max={row['negative_max_score']:.3f} feasible={row['feasible']} "
              f"short_en={short['en']:.3f} short_ru={short['ru']:.3f} balanced={row['balanced_recall']:.3f}")

    n_pairs = sweep[0]["n_pairs"]
    if n_pairs < MIN_PAIRS:
        print(f"INCOMPLETE: only {n_pairs} positive pairs (floor {MIN_PAIRS})", file=sys.stderr)
        return 2
    feasible = [row for row in sweep if row["feasible"]]
    if not feasible:
        print("INCOMPLETE: no prefix has a cutoff above every negative that keeps recall within "
              f"{RECALL_TOLERANCE}", file=sys.stderr)
        return 2
    chosen = choose_prefix(feasible)
    prefix, min_score = chosen["body_prefix_chars"], chosen["cutoff"]

    if hook.MIN_SCORE != min_score or hook.BODY_PREFIX_CHARS != prefix:
        print(f"hook constants stale: set MIN_SCORE = {min_score} and BODY_PREFIX_CHARS = {prefix} "
              f"(hook has {hook.MIN_SCORE} / {hook.BODY_PREFIX_CHARS}), then re-run", file=sys.stderr)
        return 3

    by_terms = {}
    for n_terms in QUERY_TERM_SENSITIVITY:
        pairs = positive_pairs(paths, texts, hook, n_terms)
        scores = hit_scores(pairs, paths, texts, hook, prefix)
        by_terms[str(n_terms)] = {
            "n_pairs": len(pairs),
            "no_cutoff": round(recall(scores), 3),
            "with_cutoff": round(recall(scores, min_score), 3),
        }
    result = {
        "sample_source": SAMPLE_SOURCE,
        "date": datetime.date.today().isoformat(),
        "corpus": {"root": "memory-global/leaves", "leaves": len(paths)},
        "n_positive_pairs": n_pairs,
        "short_tasks_per_language": len(SHORT_TASKS),
        "short_recall_at_3": {lang: round(chosen[f"short_{lang}"], 3) for lang in ("en", "ru")},
        "prefix_selection": "mean of context and short task recall after cutoff, languages weighted equally",
        "n_negative_prompts": len(NEGATIVE_PROMPTS),
        "top_k": TOP_K,
        "query_terms": CALIBRATION_QUERY_TERMS,
        "recall_at_3": {
            "no_cutoff": round(chosen["recall_no_cutoff"], 3),
            "with_cutoff": round(chosen["recall_with_cutoff"], 3),
        },
        "min_score": min_score,
        "max_negative_score": round(chosen["negative_max_score"], 3),
        "body_prefix_chars": prefix,
        "prefix_sweep": [
            {k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items()} for row in sweep
        ],
        "recall_by_query_terms": by_terms,
        "latency_ms": latency_ms(hook, args.runs),
        "bias": BIAS_NOTE,
    }
    text = json.dumps(result, indent=2, sort_keys=False) + "\n"
    if args.no_write:
        print(text, end="")
    else:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {args.out.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
