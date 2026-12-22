"""`restore --mounts-only`: the mounts registered in the arc registry are mounted again, and no
snapshot, session or disk cleanup is involved.

The world is the `RWorld` of test_claude_recover.py after a fall of the mounts: the registry
names four mounts, the mount table lists one of them, and no snapshot exists unless a test
plants one.
"""
from __future__ import annotations

import fcntl
import json
import threading
from pathlib import Path

import pytest

from test_claude_recover import FIXTURES, RWorld, T0, load_module

DEAD = "[Errno 107] Transport endpoint is not connected"


class MountsWorld(RWorld):
    """RWorld with a registry of four mounts, the first of which is still listed as mounted."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.stores = root / "stores"
        self.listed = root / "home" / "task-mounts" / "anchor"
        self.under_home = root / "home" / "task-mounts" / "ticket"
        self.outside = root / "place" / "vartmp" / "scratch" / "tree"
        self.gone = root / "home" / "task-mounts" / "gone"
        for name in ("listed", "under_home", "outside"):
            (self.stores / name).mkdir(parents=True)
            getattr(self, name).mkdir(parents=True)
        self.registry = root / "arc" / "mount-points"
        self.registry.parent.mkdir()
        self.write_registry("indented")
        self.mounted_file.write_text(f"{self.listed}\n")
        self.set_disk(40)

    def registered(self) -> list[tuple[Path, Path]]:
        return [(self.listed, self.stores / "listed"), (self.under_home, self.stores / "under_home"),
                (self.outside, self.stores / "outside"), (self.gone, self.stores / "gone")]

    def write_registry(self, shape: str) -> None:
        rows = []
        for mount, store in self.registered():
            block = [f'Mount: "{mount}"', f'Store: "{store}"']
            rows += ["MountPoints {", *(f"  {line}" for line in block), "}"] if shape == "indented" else block
        self.registry.write_text("\n".join(rows) + "\n")

    def env(self, **kw):
        """The world's environment plus any other variable a test hands to one run."""
        world = {key: kw.pop(key) for key in ("boot", "now", "config_dirs") if key in kw}
        env = super().env(**world)
        env.update({"HOME": str(self.root / "home"), "CLAUDE_RECOVER_ARC_REGISTRY": str(self.registry)}, **kw)
        return env

    def mounts_only(self, *args, expect=0, **extra):
        res = self.run("restore", "--mounts-only", *args, boot="boot-2", **extra)
        assert res.returncode == expect, res.stderr
        return res

    def mounts_plan(self, *args, **extra) -> dict:
        return json.loads(self.mounts_only("--format", "json", *args, **extra).stdout)

    def mounted_targets(self) -> list[str]:
        return self.mounted_file.read_text().splitlines()


@pytest.fixture
def mw(tmp_path):
    return MountsWorld(tmp_path)


def decisions(plan: dict) -> dict[str, str]:
    return {m["target"]: m["action"] for m in plan["mounts"]}


def entry(plan: dict, target: Path) -> dict:
    return next(m for m in plan["mounts"] if m["target"] == str(target))


def mount_calls(mw: MountsWorld) -> list[str]:
    return [c.split()[1] for c in mw.calls() if c.startswith("mount ")]


def test_a_dry_run_plans_the_mounts_phase_alone_and_names_every_registered_mount(mw):
    plan = mw.mounts_plan("--dry-run")
    assert plan["dry_run"] is True
    assert plan["phases"] == ["mounts"] and plan["sessions"] == [] and plan["disk"]["actions"] == []
    assert plan["disk"]["level"] == "warn"
    assert decisions(plan) == {
        str(mw.listed): "already-mounted", str(mw.under_home): "mount",
        str(mw.outside): "mount", str(mw.gone): "store-gone",
    }
    assert all(m["status"] == "planned" for m in plan["mounts"] if m["action"] == "mount")
    assert mw.calls() == ["hook mounts dry=1 level=warn"]
    assert mw.mounted_targets() == [str(mw.listed)] and not mw.state.exists()
    report = mw.mounts_only("--dry-run").stdout
    for target in (mw.listed, mw.under_home, mw.outside, mw.gone):
        assert str(target) in report
    assert "store-gone" in report and "level=warn" in report


def test_a_real_run_mounts_through_the_hook_alone_and_reopens_no_session(mw):
    assert mw.run("snapshot", boot="boot-1", now=T0).returncode == 0
    assert mw.last_snapshot()["sessions"]
    mw.log_file.write_text("")
    plan = mw.mounts_plan()
    assert plan["dry_run"] is False
    assert decisions(plan) == {
        str(mw.listed): "already-mounted", str(mw.under_home): "mount",
        str(mw.outside): "mount", str(mw.gone): "store-gone",
    }
    assert all(m["status"] == "done" for m in plan["mounts"] if m["action"] == "mount")
    assert mw.calls() == ["hook mounts dry=0 level=warn", f"mount {mw.under_home}", f"mount {mw.outside}"]
    assert plan["sessions"] == [] and plan["summary"]["failed"] == 0
    assert json.loads((mw.state / "restore-plan.json").read_text())["mounts"] == plan["mounts"]


def test_below_ten_gib_a_mount_that_is_not_essential_is_left_out_and_named(mw):
    (mw.hooks / "essential-mounts.txt").write_text(f"{mw.outside}\n")
    mw.set_disk(5)
    plan = mw.mounts_plan()
    left_out = entry(plan, mw.under_home)
    assert (left_out["action"], left_out["status"]) == ("low-space", "skipped")
    assert "10 GiB" in left_out["reason"]
    assert plan["disk"]["level"] == "hard" and entry(plan, mw.outside)["status"] == "done"
    assert mount_calls(mw) == [str(mw.outside)]
    report = mw.mounts_only().stdout
    assert "low-space" in report and "10 GiB" in report and str(mw.under_home) in report


def test_a_mount_directory_that_holds_files_is_mounted_over_and_named(mw):
    (mw.under_home / "notes.txt").write_text("left there")
    report = mw.mounts_only("--dry-run").stdout
    plan = mw.mounts_plan()
    over_files = entry(plan, mw.under_home)
    assert (over_files["action"], over_files["status"]) == ("mount", "done")
    assert "holds files" in over_files["reason"]
    assert "holds files" in report and str(mw.under_home) in report


def test_a_mount_the_hook_could_not_make_is_named_with_what_the_hook_said(mw):
    res = mw.mounts_only(expect=1, HOOK_FAILS_FOR=str(mw.outside))
    plan = mw.mounts_plan(expect=1, HOOK_FAILS_FOR=str(mw.outside))
    failed = entry(plan, mw.outside)
    assert (failed["action"], failed["status"]) == ("hook-failed", "failed")
    assert "the store is unreadable" in failed["reason"]
    assert plan["summary"]["failed"] == 1
    assert str(mw.outside) not in mw.mounted_targets()
    assert "hook-failed" in res.stdout and "the store is unreadable" in res.stdout


def test_a_listed_mount_whose_probe_fails_is_a_dead_entry_and_is_not_planned(monkeypatch):
    mod = load_module()
    monkeypatch.setattr(mod, "is_mounted", lambda target: True)
    monkeypatch.setattr(mod, "statvfs_probe", lambda target: DEAD)
    (dead,) = mod.decide_registered_mounts([{"mount": "/mnt/fallen", "store": "/stores/fallen"}], "ok", [])
    assert (dead["action"], dead["status"]) == ("dead-entry", "skipped")
    assert dead["reason"] == f"fallen though listed: {DEAD}"
    registered = [{"mount": "/mnt/fallen", "store": "/stores/fallen"}]
    config = {"dry_run": False, "essential": [], "hooks": [], "warnings": []}
    plan = mod.build_mounts_only_plan(Path("/mnt/registry"), registered,
                                      {"free_gib": 100.0, "free_pct": 25.0, "level": "ok"}, config)
    plan["mounts"] = [dead]
    report = mod.render_text(plan)
    assert "fallen though listed" in report and "/mnt/fallen" in report


def test_a_listed_mount_whose_probe_never_answers_is_a_dead_entry(monkeypatch):
    mod = load_module()
    released = threading.Event()
    monkeypatch.setattr(mod, "is_mounted", lambda target: True)
    monkeypatch.setattr(mod, "statvfs_probe", lambda target: released.wait() and None)
    monkeypatch.setattr(mod, "PROBE_TIMEOUT_S", 0.2)
    try:
        (dead,) = mod.decide_registered_mounts([{"mount": "/mnt/frozen", "store": "/stores/frozen"}], "ok", [])
    finally:
        released.set()
    assert dead["action"] == "dead-entry"
    assert dead["reason"] == "fallen though listed: probe did not answer within 0.2 seconds"


@pytest.mark.parametrize("flags", [("--snapshot", "/x/snap.json"), ("--mode", "continue"),
                                   ("--simulate-reboot", "--dry-run"), ("--any-boot",), ("--auto",)])
def test_mounts_only_refuses_the_flags_of_the_snapshot_and_the_session_paths(mw, flags):
    res = mw.run("restore", "--mounts-only", *flags, boot="boot-2")
    assert res.returncode == 2 and flags[0] in res.stderr
    assert mw.calls() == []


def test_the_plain_restore_without_a_snapshot_names_the_mounts_only_command(mw):
    res = mw.run(boot="boot-2")
    assert res.returncode == 1 and "restore --mounts-only" in res.stderr
    res = mw.run("--auto", boot="boot-2")
    assert res.returncode == 0 and "restore --mounts-only" in res.stderr


def test_the_registry_reader_reads_the_indented_shape_of_the_registry_file():
    mod = load_module()
    assert mod.read_arc_registry(FIXTURES / "arc-mount-points") == [
        {"mount": "/home/u/task-mounts/main", "store": "/home/u/.arc/stores/_home_u_task-mounts_main"},
        {"mount": "/place/vartmp/scratch-123/tree",
         "store": "/home/u/.arc/stores/_place_vartmp_scratch-123_tree"},
        {"mount": "/home/u/task-mounts/ticket", "store": "/home/u/.arc/stores/_home_u_task-mounts_ticket"},
    ]


def test_the_registry_reader_reads_keys_at_line_start_too(mw):
    mw.write_registry("flat")
    assert load_module().read_arc_registry(mw.registry) == [
        {"mount": str(mount), "store": str(store)} for mount, store in mw.registered()]


def test_the_run_leaves_the_registry_as_it_was(mw):
    before = mw.registry.read_bytes()
    mw.mounts_plan()
    assert mw.registry.read_bytes() == before


def test_a_registry_that_cannot_be_read_is_an_error_and_nothing_is_mounted(mw):
    absent = mw.root / "arc" / "absent"
    res = mw.mounts_only(expect=1, CLAUDE_RECOVER_ARC_REGISTRY=str(absent))
    assert "cannot read the registry" in res.stderr and str(absent) in res.stderr
    assert mw.calls() == []


def test_an_empty_registry_mounts_nothing_and_says_so(mw):
    mw.registry.write_text("")
    plan = mw.mounts_plan()
    assert plan["mounts"] == [] and plan["warnings"] == [f"no mounts are registered in {mw.registry}"]
    assert mw.calls() == ["hook mounts dry=0 level=warn"] and plan["summary"]["failed"] == 0


def test_a_second_restore_is_refused_while_the_first_one_holds_the_lock(mw):
    mw.state.mkdir()
    with open(mw.state / "restore.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        res = mw.mounts_only(expect=1)
    assert "another restore is running" in res.stderr
    assert mw.calls() == []
