"""Tests for the `broken-memory-links` reaper (scripts/reaper/builtin/broken_memory_links.py).

Hermetic: the agent home (its projects root, its kept snapshot, its opt-in file), the harness
projects root and the sweep's pending ledger are built under tmp_path and handed to the module
through its own seams (HOME, the absent CLAUDE_CONFIG_DIR, PENDING_SEED_FILE); no test reads the
real auto-memory roots, the real snapshot or the real pending.tsv. Time is ``ctx.now``; the
judgment is pure lstat/readlink/stat, so no /proc sweep exists to stub.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reaper.builtin import broken_memory_links as bml  # noqa: E402
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused  # noqa: E402
from reaper import liveness  # noqa: E402

DAY = 86400.0


def refusal(path: str, ctx: ReapContext) -> str:
    """The reason ``remove`` gave for refusing ``path`` (the test fails if it did not refuse)."""
    with pytest.raises(RemovalRefused) as refused:
        bml.remove(path, ctx)
    return str(refused.value)


def by_path(verdicts) -> dict:
    return {v.path: v for v in verdicts}


def reason_of(verdict) -> str:
    return dict(tag.split("=", 1) for tag in verdict.tags if "=" in tag).get("reason", "")


class World:
    def __init__(self, root: Path):
        self.root = root
        self.user_home = root / "userhome"
        self.agent_home = self.user_home / ".claude-agent"
        self.projects = self.agent_home / "projects"
        self.harness_projects = self.user_home / ".claude" / "projects"
        self.pending = root / "state" / "agent-hygiene-sweep" / "pending.tsv"
        for path in (self.projects, self.harness_projects, self.pending.parent):
            path.mkdir(parents=True)
        self.t0 = time.time()

    def memory(self, project: str = "proj-a", root: str = "agent") -> Path:
        base = self.projects if root == "agent" else self.harness_projects
        path = base / project / "memory"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def broken_link(self, parent: Path, name: str = "gone.md", target: str = "../gone-leaf.md") -> Path:
        path = parent / name
        path.symlink_to(target)
        return path

    def kept(self, first_seen: "dict[str, float]") -> None:
        path = self.agent_home / "reaper" / "kept" / f"{bml.NAME}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"reaper": bml.NAME, "pass_time": "x", "first_seen": first_seen}), encoding="utf-8")

    def seed(self, rows: "list[tuple[str, float, str]]") -> None:
        self.pending.write_text("\n".join(f"{path}\t{epoch}\t{category}" for path, epoch, category in rows) + "\n",
                                encoding="utf-8")

    def opt_in(self, value: str = "true") -> None:
        path = self.agent_home / "reaper" / "opt-in.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{bml.NAME} = {value}\n", encoding="utf-8")

    def ctx(self, *, dry_run: bool = False, now: "float | None" = None, params=None) -> ReapContext:
        return ReapContext(
            now=self.t0 if now is None else now, dry_run=dry_run, project_dir=self.root / "project",
            deadletter_dir=self.root / "dead", scope_records=[], params=params or {},
        )


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    built = World(tmp_path.resolve())
    monkeypatch.setenv("HOME", str(built.user_home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_AGENT_HOME", raising=False)
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(bml, "PENDING_SEED_FILE", str(built.pending))
    return built


# ── which links are candidates ─────────────────────────────────────────────


def test_a_broken_link_under_each_memory_root_is_found(world):
    agent_link = world.broken_link(world.memory("proj-a"))
    harness_link = world.broken_link(world.memory("proj-b", root="harness"))
    verdicts = by_path(bml.scan(world.ctx()))
    assert set(verdicts) == {str(agent_link), str(harness_link)}


def test_links_outside_memory_subtrees_are_never_candidates(world):
    transcripts = world.projects / "proj-a" / "transcripts"
    transcripts.mkdir(parents=True)
    world.broken_link(transcripts)
    world.broken_link(world.projects / "proj-a")
    world.broken_link(world.projects, name="loose.md")
    assert bml.scan(world.ctx()) == []


def test_a_symlinked_memory_directory_is_not_entered(world):
    elsewhere = world.root / "elsewhere"
    (elsewhere / "real-memory").mkdir(parents=True)
    world.broken_link(elsewhere / "real-memory")
    project = world.projects / "proj-a"
    project.mkdir(parents=True)
    (project / "memory").symlink_to(elsewhere / "real-memory")
    assert bml.scan(world.ctx()) == []


def test_a_broken_link_whose_target_exists_is_kept_target_appeared(world):
    link = world.broken_link(world.memory())
    (link.parent.parent / "gone-leaf.md").write_text("back\n", encoding="utf-8")
    verdict = by_path(bml.scan(world.ctx()))[str(link)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, bml.TARGET_APPEARED)


def test_a_link_of_a_foreign_uid_is_kept_foreign_owner(world, monkeypatch):
    link = world.broken_link(world.memory())
    real_uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real_uid + 1)
    verdict = by_path(bml.scan(world.ctx()))[str(link)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, bml.FOREIGN_OWNER)


def test_an_unreadable_target_keeps_the_link_with_os_error(world, monkeypatch):
    link = world.broken_link(world.memory())

    def denied(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(os, "readlink", denied)
    verdict = by_path(bml.scan(world.ctx()))[str(link)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.OS_ERROR)


# ── the first-seen grace ───────────────────────────────────────────────────


def test_a_new_broken_link_is_kept_pending_grace_and_stamped_now(world):
    link = world.broken_link(world.memory())
    verdicts = bml.scan(world.ctx(now=world.t0))
    assert reason_of(by_path(verdicts)[str(link)]) == bml.PENDING_GRACE
    assert bml.snapshot_extra(verdicts)[bml.FIRST_SEEN_KEY] == {str(link): world.t0}


def test_the_previous_snapshot_first_seen_is_carried_forward(world):
    world.opt_in()
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 1 * DAY})
    assert reason_of(by_path(bml.scan(world.ctx()))[str(link)]) == bml.PENDING_GRACE
    world.kept({str(link): world.t0 - 10 * DAY})
    assert by_path(bml.scan(world.ctx()))[str(link)].action == REMOVE


def test_the_default_grace_is_three_days_and_only_the_param_moves_it(world):
    world.opt_in()
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 2.9 * DAY})
    verdict = by_path(bml.scan(world.ctx()))[str(link)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, bml.PENDING_GRACE)
    world.kept({str(link): world.t0 - 3.1 * DAY})
    assert by_path(bml.scan(world.ctx()))[str(link)].action == REMOVE
    one_day = {bml.NAME: {bml.GRACE_KEY: 1}}
    world.kept({str(link): world.t0 - 2 * DAY})
    assert by_path(bml.scan(world.ctx(params=one_day)))[str(link)].action == REMOVE


@pytest.mark.parametrize("value", [0, -3, "x", True, 1.5])
def test_a_grace_param_that_is_not_an_integer_of_at_least_one_keeps_everything(world, value):
    world.opt_in()
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 10 * DAY})
    verdict = by_path(bml.scan(world.ctx(params={bml.NAME: {bml.GRACE_KEY: value}})))[str(link)]
    assert verdict.action == KEEP
    assert reason_of(verdict) in (bml.GRACE_UNSET, bml.GRACE_BELOW_FLOOR)


def test_the_first_live_pass_seeds_first_seen_from_the_sweep_pending_tsv(world):
    world.opt_in()
    link = world.broken_link(world.memory())
    other = world.broken_link(world.memory(), name="other.md")
    world.seed([
        (str(link), world.t0 - 10 * DAY, "A1"),
        (str(other), world.t0 - 10 * DAY, "A2"),
        ("garbage-line", "not-a-number", "A1"),
    ])
    verdicts = by_path(bml.scan(world.ctx()))
    assert verdicts[str(link)].action == REMOVE
    assert reason_of(verdicts[str(other)]) == bml.PENDING_GRACE


def test_once_a_snapshot_exists_the_seed_is_not_used_again(world):
    world.opt_in()
    link = world.broken_link(world.memory())
    world.seed([(str(link), world.t0 - 10 * DAY, "A1")])
    world.kept({})
    assert reason_of(by_path(bml.scan(world.ctx()))[str(link)]) == bml.PENDING_GRACE


def test_snapshot_extra_carries_only_the_links_still_broken(world):
    memory = world.memory()
    link = world.broken_link(memory)
    healed = world.broken_link(memory, name="healed.md", target="../healed-leaf.md")
    old = {str(link): world.t0 - 10 * DAY, str(healed): world.t0 - 10 * DAY}
    world.kept(old)
    (healed.parent.parent / "healed-leaf.md").write_text("back\n", encoding="utf-8")
    extra = bml.snapshot_extra(bml.scan(world.ctx()))
    assert extra[bml.FIRST_SEEN_KEY] == {str(link): old[str(link)]}


# ── the opt-in gate ───────────────────────────────────────────────────────


def test_without_opt_in_a_live_pass_keeps_what_it_would_remove(world):
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 10 * DAY})
    verdict = by_path(bml.scan(world.ctx()))[str(link)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, bml.OPT_IN_OFF)


def test_a_dry_run_still_shows_remove_without_opt_in(world):
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 10 * DAY})
    assert by_path(bml.scan(world.ctx(dry_run=True)))[str(link)].action == REMOVE


def test_remove_refuses_without_opt_in(world):
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 10 * DAY})
    assert bml.OPT_IN_OFF in refusal(str(link), world.ctx())


@pytest.mark.parametrize("content", [f"{bml.NAME} = false\n", f'{bml.NAME} = "true"\n', f"{bml.NAME} = 1\n",
                                     "other = true\n", "= broken ["])
def test_only_the_boolean_true_enables(world, content):
    path = world.agent_home / "reaper" / "opt-in.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    link = world.broken_link(world.memory())
    world.kept({str(link): world.t0 - 10 * DAY})
    assert by_path(bml.scan(world.ctx()))[str(link)].action == KEEP


# ── removal re-judges every clause ─────────────────────────────────────────


def test_remove_deletes_the_link_itself_and_never_what_it_names(world):
    world.opt_in()
    memory = world.memory()
    link = world.broken_link(memory, name="link.md", target="../elsewhere/decoy")
    (memory.parent / "elsewhere").mkdir()
    world.kept({str(link): world.t0 - 10 * DAY})
    assert bml.remove(str(link), world.ctx()) is True
    assert not link.exists() and not link.is_symlink()
    assert (memory.parent / "elsewhere").is_dir()


def test_remove_re_judges_every_clause_before_unlinking(world):
    world.opt_in()
    memory = world.memory()
    link = world.broken_link(memory)
    world.kept({str(link): world.t0 - 10 * DAY})
    assert by_path(bml.scan(world.ctx()))[str(link)].action == REMOVE
    # the target appears between scan and remove
    (memory.parent / "gone-leaf.md").write_text("back\n", encoding="utf-8")
    assert bml.TARGET_APPEARED in refusal(str(link), world.ctx())
    assert link.is_symlink()
    # a real file takes the link's place
    (memory.parent / "gone-leaf.md").unlink()
    link.unlink()
    link.write_text("real\n", encoding="utf-8")
    assert bml.NOT_A_SYMLINK in refusal(str(link), world.ctx())
    # the link is back, but the carried grace has not passed
    link.write_text("", encoding="utf-8")
    link.unlink()
    link.symlink_to("../gone-leaf.md")
    world.kept({str(link): world.t0 - 1 * DAY})
    assert bml.PENDING_GRACE in refusal(str(link), world.ctx())
    # a path outside a memory subtree is never this reaper's to remove
    outside = world.projects / "proj-a" / "transcripts"
    outside.mkdir(parents=True)
    bad = outside / "bad.md"
    bad.symlink_to("gone")
    assert bml.OUTSIDE_MEMORY in refusal(str(bad), world.ctx())
    # a broken grace parameter refuses too
    assert bml.GRACE_UNSET in refusal(str(link), world.ctx(params={bml.NAME: {bml.GRACE_KEY: "x"}}))


# ── the summary ────────────────────────────────────────────────────────────


def test_the_summary_counts_reasons_and_first_seen(world):
    world.opt_in()
    memory = world.memory()
    link = world.broken_link(memory)
    world.broken_link(memory, name="fresh.md")
    world.seed([(str(link), world.t0 - 10 * DAY, "A1")])
    text = bml.summary(bml.scan(world.ctx()))
    assert f"{bml.NAME} removable=1" in text
    assert f"{bml.NAME} reason={bml.PENDING_GRACE} count=1" in text
    assert f"{bml.NAME} first_seen=2" in text


def test_an_empty_scan_still_renders_a_summary(world):
    assert bml.NAME in bml.summary(bml.scan(world.ctx()))