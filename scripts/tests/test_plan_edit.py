"""Whole-plan edits use a single guard cycle and leave approval to the existing commands."""
import errno
import hashlib
import json
import os
from argparse import Namespace

import pytest

from agentctl import cli
from agentctl.state import SessionState
from agentctl.store import FileStateStore
from lib import config_root

SID = "worker"
EDITS = [
    {"old_string": "Scaffold module", "new_string": "Draft step"},
    {"old_string": "Draft step", "new_string": "Create module"},
]


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def live(tmp_path, monkeypatch, fixtures_dir):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTCTL_SCRATCH_ROOTS", str(tmp_path / 'scratch'))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("AGENTCTL_EDIT_LEDGER", str(config_root.agentctl_edit_log()))
    monkeypatch.setattr(config_root, "legacy_home", lambda: tmp_path / "legacy")
    p = config_root.plans_dir() / "editable.toml"
    p.parent.mkdir()
    p.write_bytes((fixtures_dir / "plan_two_stage.toml").read_bytes().replace(b"\n", b"\r\n"))
    p.chmod(0o640)
    store = FileStateStore(config_root.agentctl_state_dir())
    store.save(SessionState(SID, "demo-two-stage", node="PLANNING", plan_path=str(p)))
    return store, p


def run(live, **kwargs):
    store, p = live
    args = dict(session=SID, plan=str(p), edits=json.dumps(EDITS),
                expect_sha256=sha(p), apply=True, preflight=False)
    a = Namespace(command="plan-edit", **(args | kwargs))
    cli.resolve_arg_text(a)
    return cli.COMMANDS["plan-edit"](a, store=store)


def test_preview_apply_and_stale_retry(live, tmp_path):
    store, p = live
    ev = store.path(SID).read_bytes()
    source = p.read_bytes()
    start = sha(p)
    edits = tmp_path / "changes.json"
    edits.write_text(json.dumps(EDITS))
    preview = run(live, apply=False, edits="@" + str(edits), preflight=True)
    assert preview.ok and "Create module" in preview.data["diff"]
    assert preview.data["preflight"]["plan_sha256"] == preview.data["after_sha256"]
    assert p.read_bytes() == source
    result = run(live)
    assert result.ok and result.data["applied"] and result.data["after_sha256"] == sha(p)
    assert result.data["diff"] == preview.data["diff"]
    assert p.read_bytes() == source.replace(b"Scaffold module", b"Create module")
    assert p.stat().st_mode & 0o777 == 0o640
    denied = run(live, expect_sha256=start)
    assert not denied.ok and "version" in denied.detail
    assert store.path(SID).read_bytes() == ev and sha(p) == result.data["after_sha256"]
    ledger = json.loads(config_root.agentctl_edit_log().read_text())
    assert (ledger["file"], ledger["tool"], ledger["session_id"]) == (str(p), "agentctl:plan-edit", SID)


@pytest.mark.parametrize("edits", [
    [], [None], {}, [{"old_string": "", "new_string": "x"}],
    [dict(EDITS[0], replace_all=True)], [dict(EDITS[0], new_string=0)],
    [dict(EDITS[0], new_string="Scaffold module")],
    [EDITS[0], {"old_string": "absent", "new_string": ""}],
    [EDITS[0], {"old_string": "[[stage]]", "new_string": ""}],
    [dict(EDITS[0], new_string='bad"toml')],
    [{"old_string": "index = 1", "new_string": "index = 2"}],
    [EDITS[0], dict(EDITS[1], new_string="Scaffold module")],
])
def test_bad_entry_no_partial_write_or_command(live, edits):
    _, p = live
    start = sha(p)
    result = run(live, edits=json.dumps(edits))
    assert not result.ok and sha(p) == start


def test_overlapping_matches_are_ambiguous(live):
    _, p = live
    p.write_bytes(p.read_bytes() + b"# zzz\n")
    assert not run(live, edits='[{"old_string":"zz","new_string":"yes"}]').ok


@pytest.mark.parametrize("kind", ["outside", "link", "hard", "part", "other", "readonly", "root-link"])
def test_only_regular_writable_plan_in_current_root(live, kind, tmp_path):
    _, p = live
    if kind == "outside":
        q = tmp_path / "other.toml"
    elif kind == "link":
        q = p.with_name("link.toml")
        q.symlink_to(p)
    elif kind == "hard":
        q = p.with_name("hard.toml")
        q.hardlink_to(p)
    elif kind == "part":
        q = p.parent / "p.parts" / "stage.toml"
        q.parent.mkdir()
    elif kind == "readonly":
        q = p
        p.chmod(0o400)
    elif kind == "root-link":
        q = p
        p.parent.rename(tmp_path / "other")
        p.parent.symlink_to(tmp_path / "other", target_is_directory=True)
    else:
        q = p.with_suffix(".sh")
    if not q.exists():
        q.write_bytes(p.read_bytes())
    original = q.read_bytes()
    assert not run(live, plan=str(q)).ok
    assert q.read_bytes() == original == p.read_bytes()


@pytest.mark.parametrize("case", ["frozen", "diagnosis", "foreign", "legacy", "alternate",
                                   "wrong-harness", "depth", "handoff", "disabled"])
def test_engine_guard(live, monkeypatch, tmp_path, case):
    store, p = live
    original = sha(p)
    if case in {"frozen", "diagnosis"}:
        st = store.load(SID)
        st.node = "APPROVED" if case == "frozen" else "DIAGNOSING"
        store.save(st)
    elif case in {"foreign", "legacy"}:
        other = store if case == "foreign" else FileStateStore(config_root.agentctl_legacy_state_dir())
        other.save(SessionState("holder", "other", node="APPROVED", plan_path=str(p)))
    elif case == "alternate":
        other = FileStateStore(tmp_path / "other")
        other.save(store.load(SID))
        live = other, p
    elif case == "wrong-harness":
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "other")
    elif case == "depth":
        monkeypatch.setenv("AGENT_RECURSION_DEPTH", "1")
    elif case == "handoff":
        monkeypatch.setenv("AGENTCTL_NORM_HANDOFF", "child")
    else:
        monkeypatch.setenv("AGENTCTL_PLAN_EDIT", "0")
    assert not run(live).ok and sha(p) == original


def test_disk_full_does_not_truncate(live, monkeypatch):
    _, p = live
    original = sha(p)

    def no_space(fd):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(os, "fsync", no_space)
    r = run(live)
    assert not r.ok and "full" in r.detail
    assert sha(p) == original and list(p.parent.iterdir()) == [p]


@pytest.mark.parametrize("race", ["content", "node"])
def test_drift_while_flushing_is_preserved(live, monkeypatch, race):
    store, p = live
    original = p.read_bytes()
    changed = original + b"# concurrent edit\n"

    real_fsync = os.fsync

    def after_write(fd):
        monkeypatch.setattr(os, 'fsync', real_fsync)
        if race == "content":
            p.write_bytes(changed)
        else:
            session = store.load(SID)
            session.node = "APPROVED"
            store.save(session)

    monkeypatch.setattr(os, "fsync", after_write)
    assert not run(live).ok
    assert p.read_bytes() == (original if race == "node" else changed)
    assert list(p.parent.iterdir()) == [p]

def test_scope_and_owner_are_checked_once_per_batch(live, monkeypatch):
    from agentctl import plan_edit

    calls = []
    gate = plan_edit._hook("hook-state-gate")
    scope = plan_edit._hook("hook-scope-conflict")
    monkeypatch.setattr(gate, "foreign_plan_owner", lambda p, own: calls.append(p))
    monkeypatch.setattr(scope, "evaluate", lambda *a, **k: ("block", "busy scope"))
    assert run(live).detail == "busy scope"
    monkeypatch.setattr(scope, "evaluate", lambda *a, **k: ("warn", "check scope"))
    r = run(live)
    assert r.ok and r.data["warnings"] == ["check scope"]
    assert calls == [str(live[1])] * 2


def test_new_writers_cannot_be_granted_to_a_child():
    from lib.widening_targets import AGENTCTL_USER_AUTHORITY_VERBS
    assert {"plan-edit", "pr-round"} <= AGENTCTL_USER_AUTHORITY_VERBS


def test_reader_rechecks_pinned_inputs_before_replacing(live):
    from pathlib import Path
    from agentctl import plan_refs

    _, p = live
    done = plan_refs.plan_externalize(p, stage=1, field="expected_result_image")
    part = Path(done["field_file"])
    assert run(live, apply=False).ok
    index = p.read_bytes()
    part.write_bytes(part.read_bytes() + b"\n")
    denial = run(live)
    assert not denial.ok and p.read_bytes() == index


def test_two_writers_from_the_same_version_only_commit_once(live, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from agentctl import plan_edit

    _, p = live
    start, body = sha(p), p.read_bytes()
    barrier = Barrier(2, timeout=10)
    original = plan_edit._replace

    def replace(*args):
        barrier.wait()
        original(*args)

    monkeypatch.setattr(plan_edit, "_replace", replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(run, live, expect_sha256=start,
                        edits=json.dumps([dict(EDITS[0], new_string=value)]))
            for value in ("One", "Two")
        ]
        results = [f.result() for f in futures]
    assert sum(r.ok for r in results) == 1
    assert next(r for r in results if r.ok).data["after_sha256"] == sha(p)
    assert p.read_bytes() in [body.replace(b"Scaffold module", value) for value in (b"One", b"Two")]
    assert len(config_root.agentctl_edit_log().read_text().splitlines()) == 1
    assert list(p.parent.iterdir()) == [p]


def test_directory_sync_error_reports_committed_version(live, monkeypatch):
    import stat

    _, p = live
    sync = os.fsync

    def fail_dir(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.ENOSPC, "directory full")
        sync(fd)

    monkeypatch.setattr(os, "fsync", fail_dir)
    r = run(live)
    assert r.ok and sha(p) == r.data["after_sha256"]
    assert "directory sync failed" in r.data["warnings"][0]


def test_json_duplicate_key_refuses(live):
    r = run(live, edits='[{"old_string":"x","old_string":"Scaffold module","new_string":"y"}]')
    assert not r.ok and "duplicate key" in r.detail
