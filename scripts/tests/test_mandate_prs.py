"""The nightly PR queue is a read of GitHub, independent of permission to run a cycle."""
from __future__ import annotations

import json
import os
from pathlib import Path
import pty
import subprocess
import termios

import pytest

from mandate_cycle import driver, prs
from model_cli_path import path_with_arc_stub


def pull(n, issue, **extra):
    row = {
        "number": n, "branch": f"mandate/{issue}-20260813", "state": "OPEN", "draft": False,
        "title": f"Fix #{issue}: [core] Sample change", "created_at": "2026-08-13T23:44:00Z",
        "url": f"https://github.com/example/core/pull/{n}", "fork": False, "mergeable": "UNKNOWN",
    }
    return {**row, **extra}


def mock_api(monkeypatch, *pages, output=None, rc=0):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        text = output if output is not None else "".join(json.dumps(p) + "\n" for p in pages)
        return subprocess.CompletedProcess(argv, rc, text, "private diagnostic")

    monkeypatch.setattr(prs.subprocess, "run", run)
    return calls


def test_list_all_pages_without_a_cycle_or_local_ledger(monkeypatch, capsys, tmp_path):
    calls = mock_api(
        monkeypatch,
        [pull(42, 9, draft=True), pull(34, 8, fork=True), pull(33, 7, state="CLOSED")],
        [pull(27, 4, title="Renamed after review"), pull(31, 5, branch="mandate/manual"),
         pull(30, 2, branch="feature/2-20260813"), pull(42, 9, draft=True)],
    )
    monkeypatch.setenv("GH_REPO", "another/repo")
    monkeypatch.setenv("GIT_DIR", "/another/.git")
    monkeypatch.setenv("GIT_WORK_TREE", "/another")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert prs.main([]) == 0
    text = capsys.readouterr().out
    assert text.index("#27") < text.index("#42")
    assert "issue #4 " in text and "Renamed after review" in text
    assert "https://github.com/example/core/pull/42" in text and "draft" in text.lower()
    assert text.count("/pull/") == 2
    assert not list(tmp_path.iterdir())
    (argv, kw), = calls
    assert argv[:3] == ["gh", "api", "graphql"] and "--paginate" in argv
    assert "states: OPEN" in " ".join(argv) and "mutation" not in " ".join(argv)
    assert kw["cwd"] == Path(driver.REPO_ROOT)
    assert not {"GH_REPO", "GIT_DIR", "GIT_WORK_TREE"}.intersection(kw["env"])
    assert kw["timeout"] <= 20 and kw["env"]["GH_PROMPT_DISABLED"] == "1"


def test_cycle_cli_json_never_enters_the_cycle(tmp_path, monkeypatch, capsys):
    calls = mock_api(monkeypatch, [pull(32, 5)])
    monkeypatch.setattr(driver, "run_cycle", lambda *a: pytest.fail("unexpected live cycle"))
    assert driver.main(["prs", "--json"], cfg=driver.Config(repo=tmp_path)) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["number"] == 32 and row["issue"] == 5 and row["title"] == pull(32, 5)["title"]
    assert row["url"] == pull(32, 5)["url"] and calls[0][1]["cwd"] == tmp_path


def test_control_sequences_are_not_printed(monkeypatch, capsys):
    mock_api(monkeypatch, [pull(9, 3, title="before\x1b]2;bad\x07\n\u202eafter")])
    assert prs.main([]) == 0
    text = capsys.readouterr().out
    assert "before" in text and "after" in text
    assert not set("\x1b\x07\u202e").intersection(text)
    assert "after" in next(line for line in text.splitlines() if "before" in line)


def test_empty_is_distinct_from_an_error(monkeypatch, capsys):
    mock_api(monkeypatch, [])
    assert prs.main([]) == 0
    assert "0" in capsys.readouterr().out
    assert prs.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.parametrize(("output", "rc"), [
    ("", 1), ("[]", 1), ("", 0), ("{}", 0), ("[]\ntruncated", 0), ("[{}]", 0),
    (json.dumps([pull(42, 9, url="https://github.com/x/y/pull/42\x1b]0;title")]), 0),
])
def test_errors_never_look_like_a_current_queue(output, rc, monkeypatch, capsys):
    mock_api(monkeypatch, output=output, rc=rc)
    assert prs.main(["--json"]) != 0
    result = capsys.readouterr()
    assert not result.out and "GitHub" in result.err and "private diagnostic" not in result.err


@pytest.mark.parametrize("exc", [FileNotFoundError(), subprocess.TimeoutExpired("gh", 10)])
def test_missing_or_unresponsive_gh(exc, monkeypatch, capsys):
    def run(*a, **kw):
        raise exc

    monkeypatch.setattr(prs.subprocess, "run", run)
    assert prs.main([]) != 0
    result = capsys.readouterr()
    assert not result.out and "GitHub" in result.err


def test_greeting_is_bounded_and_compact(monkeypatch, capsys):
    calls = mock_api(monkeypatch, [pull(41, 5, title="Helpful " * 20, mergeable="CONFLICTING")])
    monkeypatch.setenv("COLUMNS", "80")
    assert prs.main(["--motd"]) == 0
    result = capsys.readouterr().out
    assert "nightly-prs" in result and "conflict" in result and "Helpful" in result
    assert "https://github.com/example/core/pull/41" in result
    assert max(map(len, result.splitlines())) <= 80
    assert calls[0][1]["timeout"] <= 2


def test_greeting_limits_only_the_display_after_filtering_all_pages(monkeypatch, capsys):
    newest = pull(10, 1, created_at="2026-08-15T12:00:00Z")
    mock_api(monkeypatch,
             [pull(40, 4), pull(60, 6), pull(90, 9, fork=True), pull(30, 3)],
             [pull(20, 2), pull(50, 5), pull(70, 7), newest, pull(80, 8, state="CLOSED"), newest])

    def listed(args):
        assert prs.main(args) == 0
        text = capsys.readouterr().out
        return text, [int(line.split()[0][1:]) for line in text.splitlines() if line.startswith("#")]

    header, numbers = listed(["--motd"])
    assert numbers == [10, 70, 60, 50, 40]
    assert "5 of 7" in header and "nightly-prs" in header and header.count("/pull/") == 5
    expected = [10, 20, 30, 40, 50, 60, 70]
    full, numbers = listed([])
    assert numbers == expected and full.count("/pull/") == len(expected)
    assert prs.main(["--json"]) == 0
    assert [row["number"] for row in json.loads(capsys.readouterr().out)] == expected


@pytest.mark.parametrize("count", [0, 3, 5])
def test_greeting_shows_every_pr_when_the_queue_fits(monkeypatch, capsys, count):
    mock_api(monkeypatch, [pull(n, n) for n in range(1, count + 1)])
    assert prs.main(["--motd"]) == 0
    text = capsys.readouterr().out
    assert text.count("/pull/") == count and f"({count})" in text


@pytest.mark.parametrize(("interactive", "tty", "env", "show"), [
    (True, True, {}, True),
    (True, True, {"SSH_CONNECTION": ""}, False),
    (True, True, {"SSH_TTY": ""}, False),
    (True, True, {"TMUX": "nested"}, False),
    (True, True, {"SSH_ORIGINAL_COMMAND": "rsync --server"}, False),
    (False, True, {}, False),
    (True, False, {}, False),
])
def test_login_greeting_is_private_and_never_breaks_the_shell(tmp_path, interactive, tty, env, show):
    binary = tmp_path / ".local/bin/nightly-prs"
    binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/sh\necho "$1" >> "$HOME/calls"\nexit 1\n')
    binary.chmod(0o700)
    script = Path(prs.__file__).with_name("ssh-greeting.sh")
    settings = dict(HOME=str(tmp_path), PATH=path_with_arc_stub(), SSH_TTY="/dev/pts/1", SSH_CONNECTION="login",
                    GREETING=str(script))
    settings.update(env)
    master, slave = pty.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        with subprocess.Popen(
            ["bash", "--noprofile", "--norc"] + (["-i"] if interactive else ["+i"]),
            stdin=slave, stdout=slave if tty else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=settings, cwd=tmp_path,
        ) as process:
            os.write(master, b'. "$GREETING"\n. "$GREETING"\necho ready > "$HOME/ready"\nexit\n')
            try:
                assert process.wait(timeout=6) == 0
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        os.close(slave)
        os.close(master)
    assert (tmp_path / "ready").read_text().strip() == "ready"
    log = tmp_path / "calls"
    assert (log.read_text().splitlines() if log.exists() else []) == (["--motd"] if show else [])
