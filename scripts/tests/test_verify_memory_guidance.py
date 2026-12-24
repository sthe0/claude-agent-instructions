"""Advice is checked against the CLI and the index. Past incidents are evidence."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("verify_memory_guidance", SCRIPTS / "verify-memory-guidance.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


@pytest.mark.parametrize("snippet", [
    "agentctl plan-review --scope order",
    "agentctl plan-review --customer-question",
    "agentctl question-candidate-dispose",
    "agentctl replan --renegotiation-decision",
    "agentctl dispatch --re-attest",
    "python3 -B ~/claude-agent-instructions/scripts/agentctl-cli.py resolve --skip-solved-marker",
    "agentctl close --skip-solved-marker",
    "spawn-specialist.py --budget medium -- --other-program-option",
    "scripts/spawn-specialist.py --budget medium",
    "spawn-specialist.py --continue-worktree /work",
    "spawn-specialist.py --project-settings",
    "record-experience.py set-last-verified --leaf a.md",
    "python3 scripts/record-experience.py extend --leaf a --context-label l --context-where w --plan p",
    "record-experience.py new --tier 1 --guidance 'check the active state'",
    "some-unrecognized-tool --wrong",
])
def test_command_fragments(snippet):
    assert check.command_error(snippet) is None


@pytest.mark.parametrize(("snippet", "error"), [
    ("agentctl question-enumerate --session x", "inactive command"),
    ("python3 scripts/agentctl-cli.py question-enumerate", "inactive command"),
    ("agentctl resolve --skip-solved-marker=no", "unexpected value"),
    ("spawn-specialist.py --budget=", "empty choice"),
    ("agentctl made-up", "unknown command"),
    ("record-experience.py extend --context old", "unknown option --context"),
    ("record-experience.py extend --leaf x --context-label y --plan z", "missing required option --context-where"),
    ("python3 scripts/record-experience.py set-last-verified --date 2026-01-01", "missing required option --leaf"),
    ("spawn-specialist.py --budget=made-up", "unknown choice"),
    ("spawn-specialist.py --bad-option", "unknown option"),
    ("record-experience.py extend '", "quotation"),
])
def test_obsolete_or_incomplete_command(snippet, error):
    assert error in check.command_error(snippet)


def test_parser_uses_only_trusted_local_scripts(tmp_path):
    # A snippet can name a script in an arbitrary directory. Even a matching
    # basename may only select the known parser shipped in the Core checkout.
    script = tmp_path / "spawn-specialist.py"
    script.write_text("raise AssertionError('loaded an example script')\n")
    check.parser_for.cache_clear()
    assert check.command_error(f"{script} --budget invalid") == "unknown choice invalid for --budget"
    with pytest.raises(ValueError):
        check.parser_for(str(script))
    with pytest.raises(ValueError):
        check.parser_for("unknown-example.py")


def example(guidance='Check the "current" state.', *, sources="[]", body="", pointer=None):
    text = ("---\nschema: difficulty/v1\ndescription: Used `agentctl question-enumerate` in 2026.\n"
            f"guidance: {json.dumps(guidance)}\nreview_sources: {sources}\n---\n"
            f"{body}\n## Contexts\n### Old example\n`agentctl question-enumerate`\n")
    root = Path("memory-global/leaves/experience")
    return {root / "case.md": text, root / "MEMORY.md":
            f"- [{pointer if pointer is not None else guidance}](case.md)\n"}


def messages(docs, tracked=None, changed=()):
    return [(kind, msg) for kind, _, msg in check.advice_errors(docs, tracked, set(changed))]


def test_factual_case_and_historical_example_are_preserved():
    assert not messages(example(body="## Current guidance\nUse `agentctl plan-review --scope order`."))
    docs = example("Check only after approval.")
    idx = next(p for p in docs if p.name == "MEMORY.md")
    docs[idx] += "- [Case](case.md) — Check only after approval. ← `source`\n"
    assert not messages(docs)
    docs[idx] += "- [Older](case.md) — Reset the state.\n"
    assert "differs" in messages(docs)[0][1]
    assert "differs" in messages(example(pointer="Always reset."))[0][1]
    assert "inactive command" in messages(example(body="## Current guidance\n`agentctl question-enumerate`"))[0][1]
    assert "unknown option" in messages(example("Run `record-experience.py extend --context foo`."))[0][1]


def test_regularities_can_use_the_link_text_before_the_provenance_list():
    docs = example("A measured observation.")
    idx = next(p for p in docs if p.name == "MEMORY.md")
    docs[idx] = "- [A measured observation.](case.md) ← `one`, `two`\n"
    assert not messages(docs)
    docs[idx] = docs[idx].replace("measured", "different")
    assert "differs" in messages(docs)[0][1]


@pytest.mark.parametrize("line", ["", "  ", "x" * 161, "split\npointer"])
def test_compact_single_line(line):
    assert any("complete guidance" in error for _, error in messages(example(line)))


def test_dependency_review_is_advisory_and_works_without_annotations():
    script = "scripts/record-experience.py"
    assert messages(example(sources=f"[{script}]"), {script}, {script}) == [("review", script)]
    assert messages(example(body="record-experience.py"), set(), {script}) == [("review", script)]
    assert not messages(example(body="record-experience.py"), set(), {"scripts/experience.py"})
    assert not messages(example(), set(), {script})
    for path in ["unknown", "../external.py", "/root/path"]:
        assert "missing review source" in messages(example(sources=f"[{path}]"), set())[0][1]
    assert "inline list" in messages(example(sources="wrong"))[0][1]


def test_never_run_a_command_from_memory(tmp_path):
    marker = tmp_path / "side-effect"
    assert check.command_error(f"agentctl next-stage $(touch {marker})") is None
    assert not marker.exists()


def test_current_section_in_a_reference_uses_the_description():
    docs = {Path("memory-global/leaves/note.md"): (
        "---\ndescription: Check version.\n---\n## Current guidance\nCheck first.\n"),
        Path("memory-global/MEMORY.md"): "- [Topic](leaves/note.md) — Check version.\n"}
    assert not messages(docs)
    docs[Path("memory-global/MEMORY.md")] = "- [Outdated](leaves/note.md)\n"
    assert "differs" in messages(docs)[0][1]


def test_legacy_difficulty_description_must_agree_with_the_index():
    root = Path("memory-global/leaves/experience")
    docs = {root / "case.md": "---\nschema: difficulty/v1\ndescription: Check scope.\n---\n",
            root / "MEMORY.md": "- [Stale](case.md)\n"}
    assert "differs" in messages(docs)[0][1]
    docs[root / "MEMORY.md"] = "- [Topic](case.md) — Check scope.\n"
    assert not messages(docs)


def test_staged_snapshot_and_since(tmp_path, monkeypatch, capsys):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "core.hooksPath=/dev/null", *args], check=True)

    monkeypatch.setattr(check, "ROOT", tmp_path)
    git("init", "--quiet")
    script = "scripts/source.py"
    docs = example(sources=f"[{script}]")
    for path, text in {**docs, Path(script): "original"}.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "base")
    (tmp_path / script).write_text("revised")
    git("add", script)
    idx = tmp_path / next(p for p in docs if p.name == "MEMORY.md")
    idx.write_text("- [Unstaged](case.md)\n")
    assert check.main(["--staged"]) == 0
    assert "review:" in capsys.readouterr().out
    assert check.main(["--since", "HEAD"]) == 1
    assert "differs" in capsys.readouterr().out
    git("add", str(idx))
    idx.write_text(docs[idx.relative_to(tmp_path)])
    assert check.main(["--staged"]) == 1
    assert check.main(["--since", "HEAD"]) == 0
    git("rm", "--quiet", "-f", script)
    assert check.main(["--staged"]) == 1
    assert "missing review source" in capsys.readouterr().out
