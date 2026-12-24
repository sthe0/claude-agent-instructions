#!/usr/bin/env python3
"""Land a branch onto trunk with ref-only git operations.

Mechanizes the dangerous, deterministic part of "land my working branch into
main": advance trunk to the branch tip and drop the now-landed branch, using
only ref pushes and a local `git branch -f` — never checkout, reset, or
clean, so the caller's working tree and index are never touched. A trunk that
moved is merged into the branch, never rebased (a continued landing, below);
three refusals remain, named below with their reasons.

A trunk that moved after the branch last took it in does not stop the landing
(a continued landing). The landing meets the moved trunk at three places and
continues at each: the local reference of the trunk, which assess reads
before any fetch (a landing decides it right after its fetch, --check by the
tip known locally); the tip fetched before the gates, when it is not an
ancestor of the branch; and a push the remote refuses because the trunk moved
since that fetch. At each place the trunk is merged into the branch with a
merge commit, never a rebase, written by git's own object commands (`git
merge-tree --write-tree`, `git commit-tree`): no working tree is checked out,
reset or cleaned, and the branch's own reference does not move. Both gates run
on the merged tree before it is pushed, and the landing is recorded with the
pushed merge commit as head and the fetched trunk tip as base. Each start of
the landing merges the trunk once. The landing stops and pushes nothing in
three cases, each named on stderr: the trunk cannot be merged without a
conflict; a gate failed on the merged tree; the trunk moved more often than
--supervise-attempts allows. A landing during which the trunk stands still
lands as before.

Three states are refused, each with a named reason and with nothing merged or
pushed: a branch that shares no commit with the trunk (that is not a trunk
that moved); a local reference of the trunk that holds a commit neither the
branch nor the tip of the trunk holds — the landing ends by moving that
reference and must not move it away from a commit that no reference would
then hold (refused with --remote-only too; in a landing it is read right after
the fetch of the tip, before any merge and any gate); and a branch whose tip
the trunk already contains (nothing to land).

Branch deletion is PART of landing, not a separate ask: once the branch tip
is pushed onto trunk, the branch (remote + local) and its linked worktree are
leftovers, so landing finishes by removing them by default. Pass --keep-branch
to opt out (e.g. a release branch cut from the landed tip must outlive it).

  land-branch.py --check [--branch B] [--trunk main] [--remote origin] [-C DIR]
      Report landability only. Zero side effects. Prints "LANDABLE: ..."
      followed by the commands that would run (exit 0), or
      "NOT-LANDABLE: <reason>" (exit 2). The command list reflects the chosen
      mode (--remote-only, --keep-branch). A branch whose trunk moved is
      LANDABLE and names the merge the landing will make, and its commands
      name that merge where the branch tip stands, since the landing makes the
      merge commit itself. Refusals are read
      against the tip of the trunk known locally (the remote-tracking ref), and
      a refusal decided that way ends by saying that no fetch was made and that
      a landing fetches the tip and decides again; a repository that holds no
      remote-tracking ref is answered by the local trunk ref alone. A final
      "SMOKE-STATUS: ..." line reports the instruction smoke record (not
      required / admitted / pending) from local state only — no fetch, no
      smoke run; a pending record does not change the exit code. A
      "SUITE-STATUS: ..." line does the same for the pre-land suite record.

  land-branch.py [--branch B] [--trunk main] [--remote origin] [-C DIR]
                 [--remote-only] [--keep-branch]
                 [--smoke-waiver REASON] [--smoke-timeout SECONDS] [--smoke-model ALIAS]
                 [--suite-waiver REASON] [--suite-timeout SECONDS]
                 [--session SID --stage N [--stage N ...]]
      Re-checks landability, then applies the instruction smoke gate and the
      suite gate (below), then runs, in order:
        git push <remote> <landing-sha>:<trunk>      (the branch tip, the merge of a moved
                                                     trunk on it, or the flaky-journal fold
                                                     on either)
        git push <remote> --delete <branch>          (unless --keep-branch)
        git branch -f <trunk> <landing-sha>          (unless --remote-only)
        git worktree remove <path>                   (the branch's worktree,
                                                      unless --keep-branch)
        git branch -D <branch>                        (unless --keep-branch)
      --remote-only skips ONLY the local `git branch -f <trunk>` step, for a
      trunk that is checked out or pinned under foreign WIP (the caller's later
      `git pull --ff-only` advances local trunk instead); landability is still
      assessed against the LOCAL trunk ref.
      --keep-branch skips ALL deletion steps (remote branch, worktree, local
      branch).
      Exit 0 on full success, 2 if refused (not landable), 3 if a
      landing-critical git command failed partway, or if the local trunk ref
      moved, while the landing ran, to a commit the pushed one does not
      contain: that ref is left where it is and a warning names the commit it
      holds (state is reported so it can be finished manually).

      --session SID --stage N (stage repeatable; both or neither, else exit 2
      before any push) hands the landing record of the start to the agentctl
      landed check of each stage, in the order given, once the start has ended:
        agentctl-cli.py record-landing --session SID --stage N
                        --head <landing-sha> --base <fetched remote tip>
                        --landing-record <path of the record>
      using the agentctl-cli.py next to this script, so a rebased delivery is
      proven from the landed range (scripts/agentctl/README.md § Landed
      checks). Until the engine takes the record for every stage the branch
      stays; a stage whose record the engine does not take keeps the branch
      and prints the exact manual command naming the main checkout's
      agentctl-cli.py. It never passes --accept-content-loss: that waiver is
      the user's.

      Landing record: every start of a landing writes one file of JSON lines
      (scripts/lib/landing_record.py names its lines) under
      $XDG_STATE_HOME/land-branch/records/<branch>/ (~/.local/state without
      XDG_STATE_HOME), and prints its path before the first attempt starts. One
      record holds every attempt of the start: its options, the time, the exit
      code, the free space of the disk read before each attempt and the lines
      each attempt printed. --check writes no record.

      Instruction smoke gate (scripts/instruction-smoke-gate.py, library
      scripts/lib/instruction_smoke_gate.py): before any push it fetches
      <remote> <trunk>, refuses (NOT-LANDABLE, exit 2, nothing pushed) unless
      the tip it fetches a second time is an ancestor of the tree it judges
      (the branch tip, or the merge commit of a continued landing), and decides
      whether the gate applies — scripts/instruction-sandbox.sh in the base or
      the candidate tree — and whether the diff touches the instruction
      surface. A diff that does is landed only on an admitted smoke record
      bound to the candidate and that remote tip: a stored record is reused,
      otherwise the smoke runs here (real CLI and hooks in an offline sandbox).
      Exactly one "SMOKE: ..." line is printed before the push. --smoke-waiver
      REASON admits an
      UNAVAILABLE live launch with the reason recorded; --smoke-timeout bounds
      that launch. The pre-push hook (githooks/pre-push) re-checks the same
      record at push time; its "pre-push:" lines are relayed on success.

      Suite gate (scripts/suite-gate.py, library scripts/lib/suite_gate.py): the
      fetched tip and its ancestry check above serve both gates. When the
      repository has scripts/suite-gate.py in the base or the candidate tree, the
      landing is admitted only on a suite record bound to the candidate and that
      tip: the full suite runs in an isolated root (minutes) unless a stored
      record admits it, and a failure the tip's own run also has does not count.
      A landing that changes only .md files under memory-global/ or docs/ is
      exempt and runs nothing. Exactly one "SUITE: ..." line is printed before
      the push; a refusal or any gate error exits 2 with nothing pushed. A test
      that failed once in the run but passed both reruns is journaled on this
      machine (<git common dir>/suite-gate/flaky-pending.jsonl, or the file
      SUITE_GATE_FLAKY_JOURNAL names); every landing first drops the journal
      entries origin/main already carries, then folds the rest into
      scripts/tests/flaky.toml as one separate commit `tests: record flaky
      tests` (trailer `Flake-Entries:`) on top of the branch tip. The suite
      gate, the smoke gate, the push (`<fold sha>:<trunk>`), the local trunk
      move and the record handed to the engine all use that commit; the
      branch ref is not moved. A landing that needs no suite (memory/docs-only)
      is not folded.
      A journal that cannot be folded is reported with a WARNING line and never
      holds a landing.
      --suite-waiver REASON admits an UNAVAILABLE suite run (never a FAIL), with
      the reason recorded; --suite-timeout bounds each suite run (default:
      config.md suite-gate-timeout-s). The pre-push hook re-checks the same
      record at push time.

      Exit-code asymmetry (deliberate, not an accident): a remote-branch delete
      failure keeps the established exit 3 (backward-compat). Worktree / local-
      branch cleanup refusals stay exit 0 with a WARNING — the LANDING itself
      already succeeded, and the leftover branch is visible to the resolution-
      reminder probe (hook-resolution-reminder.py), which will nudge its
      deletion at the next gate.

      --supervise runs the whole landing detached from this process tree, and
      every attempt of it lands the branch that was given or that was checked
      out when the process started, whatever is checked out when an attempt
      begins. A start made in a directory that is no repository, or on a
      detached HEAD with no --branch given, is refused on exit 2 before a
      supervisor starts, and writes no record. A landing behind a saturated
      machine-wide test-slot queue needs hours of patience, and a foreground
      or harness-tracked process does not have them:
      session compaction, session end and any harness background-task runtime
      cap all cut it short mid-queue. With --supervise the process double-forks
      into its own session, and the detached supervisor retries the landing
      (--supervise-attempts times, sleeping --supervise-retry-sleep seconds
      between) while ONLY transient refusals repeat — a slot-queue expiry, an
      UNAVAILABLE gate record, or earlyoom SIGTERMing the child in any phase
      (the machine's memory watchdog; a landing process is collateral, not
      the hog), the outcomes a saturated machine produces for hours. A start
      that ended because the trunk moved after its tip was fetched repeats too:
      each start merges the trunk once, until --supervise-attempts starts were
      made, and then the supervisor stops and names that (the third stop of a
      continued landing). Any other refusal (exit 2: a conflict, a failing
      gate, or one of the three refusals named above) or a SIGKILL stops
      the supervisor at once — the first two need a
      human, the last means the machine insists. Progress
      and terminal status (LANDED / FAILED / GAVE_UP) land in
      /tmp/land-<branch>.state, one line with the supervisor pid; each
      attempt's full output appends to /tmp/land-<branch>.log. The foreground
      process prints both paths and exits 0 immediately; a waiter on the
      supervisor pid (scripts/wait-for-pid.sh) reports the terminal state.
      Exit 2 when --supervise is combined with --check.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import instruction_smoke_gate as gate  # noqa: E402
from lib import flake_list  # noqa: E402
from lib import landing_record  # noqa: E402
from lib import suite_gate  # noqa: E402
try:
    from lib.telemetry import live  # noqa: E402
except Exception:  # telemetry must never stop a landing
    live = None


def _emit_landing(phase: str, session, payload: dict) -> None:
    """One landing event; fail-open, a no-op when the telemetry layer could not be imported."""
    try:
        live.emit_landing(phase, session, payload)
    except Exception:
        pass

AGENTCTL_CLI = Path(__file__).resolve().parent / "agentctl-cli.py"
#: Where the supervisor names the record of the start to the attempt it starts;
#: an attempt that reads it writes to the record and starts none.
ATTEMPT_OF = "LAND_BRANCH_RECORD"
#: A stand-in the tests put in the place of the engine's command.
ENGINE_CLI = "LAND_BRANCH_ENGINE_CLI"


def _git(args, cwd, env=None):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, env=env
    )


def _rev_parse(repo_root, ref):
    proc = _git(["rev-parse", "--verify", "--quiet", ref], repo_root)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _repository_root(repo_dir):
    """The root of the repository that holds `repo_dir`; None when it holds none, with the
    line that says so printed."""
    proc = _git(["rev-parse", "--show-toplevel"], repo_dir)
    if proc.returncode != 0:
        print(f"[land-branch] not a git repository: {repo_dir}", file=sys.stderr)
        return None
    return proc.stdout.strip()


def _resolve_branch(repo_root, explicit_branch):
    """Returns (branch, error). error is set iff branch could not be inferred."""
    if explicit_branch:
        return explicit_branch, None
    proc = _git(["symbolic-ref", "--short", "-q", "HEAD"], repo_root)
    if proc.returncode != 0:
        return None, "detached HEAD: cannot infer branch (pass --branch explicitly)"
    return proc.stdout.strip(), None


@dataclass
class Assessment:
    ok: bool
    reason: str
    branch: str | None
    trunk: str
    remote: str
    branch_sha: str | None = None
    remote_only: bool = False
    keep_branch: bool = False
    trunk_sha: str | None = None
    merges_trunk: bool = False

    def commands(self) -> list[str]:
        if not self.ok:
            return []
        # A landing that merges a moved trunk pushes the merge it makes, and that
        # commit does not exist yet: the list names it where the branch tip stands.
        merge = f"<merge of {self.remote}/{self.trunk} into {self.branch}>" if self.merges_trunk else None
        cmds = [f"git push {self.remote} {merge or self.branch}:{self.trunk}"]
        if not self.keep_branch:
            cmds.append(f"git push {self.remote} --delete {self.branch}")
        if not self.remote_only:
            cmds.append(f"git branch -f {self.trunk} {merge or self.branch_sha}")
        if not self.keep_branch:
            cmds.append(f"git worktree remove <worktree-on-{self.branch}>")
            cmds.append(f"git branch -D {self.branch}")
        return cmds


def _is_ancestor(repo_root, a, b) -> bool:
    return _git(["merge-base", "--is-ancestor", a, b], repo_root).returncode == 0


def _moved_reason(remote, trunk, branch) -> str:
    return f"the trunk moved: the landing merges {remote}/{trunk} into {branch!r}"


def _local_trunk_refusal(trunk, branch, decided_by) -> str:
    """The refusal a moved trunk cannot repair: the local trunk ref holds a commit
    neither the branch nor the trunk tip holds, and the landing ends by moving that
    ref — it must not move it away from a commit that no reference would then hold."""
    return (
        f"non-fast-forward: {trunk!r} is not an ancestor of {branch!r} and holds a commit "
        f"neither {branch!r} nor the trunk tip holds; the landing ends by moving {trunk!r} "
        f"and must not move it away from a commit that no reference would then hold "
        f"({decided_by})"
    )


def assess(repo_root, branch_arg, trunk, remote, remote_only=False, keep_branch=False,
           defer_moved_trunk=False) -> Assessment:
    """Landability of the branch against the trunk. The local trunk ref is read before
    any fetch; ``defer_moved_trunk`` (a landing) leaves the one refusal that needs the
    tip to the landing itself, which reads it right after its fetch — an older
    locally known tip must not answer for the fetched one."""
    def _mk(ok, reason, branch, branch_sha=None, trunk_sha=None, merges=False):
        return Assessment(
            ok, reason, branch, trunk, remote, branch_sha,
            remote_only=remote_only, keep_branch=keep_branch, trunk_sha=trunk_sha,
            merges_trunk=merges,
        )

    branch, err = _resolve_branch(repo_root, branch_arg)
    if err:
        return _mk(False, err, branch)

    if branch == trunk:
        return _mk(False, f"branch equals trunk ({branch!r})", branch)

    branch_sha = _rev_parse(repo_root, branch)
    if branch_sha is None:
        return _mk(False, f"branch ref not found: {branch!r}", branch)

    trunk_sha = _rev_parse(repo_root, trunk)
    if trunk_sha is None:
        return _mk(False, f"trunk ref not found: {trunk!r}", branch, branch_sha)

    if trunk_sha == branch_sha:
        return _mk(
            False,
            f"nothing to land: {trunk!r} is already at {branch!r}'s tip",
            branch, branch_sha, trunk_sha,
        )

    if _is_ancestor(repo_root, trunk_sha, branch_sha):
        # The local trunk ref is contained in the branch: a clean fast-forward,
        # unless the locally known tip already moved beyond it (--check names that
        # merge; a landing's own fetch decides it).
        if not defer_moved_trunk:
            known = _rev_parse(repo_root, f"refs/remotes/{remote}/{trunk}")
            if known is not None and not _is_ancestor(repo_root, known, branch_sha):
                return _mk(True, _moved_reason(remote, trunk, branch), branch, branch_sha, trunk_sha, merges=True)
        return _mk(True, "clean fast-forward", branch, branch_sha, trunk_sha)

    if _git(["merge-base", trunk_sha, branch_sha], repo_root).returncode != 0:
        return _mk(
            False,
            f"non-fast-forward: {trunk!r} shares no commit with {branch!r} "
            "(unrelated histories: not a trunk that moved)",
            branch, branch_sha, trunk_sha,
        )

    if _is_ancestor(repo_root, branch_sha, trunk_sha):
        return _mk(
            False,
            f"nothing to land: {trunk!r} already contains {branch!r}'s tip",
            branch, branch_sha, trunk_sha,
        )

    # The trunk moved out of the branch's line; the branch can merge it in.
    if defer_moved_trunk:
        return _mk(True, _moved_reason(remote, trunk, branch), branch, branch_sha, trunk_sha, merges=True)
    known = _rev_parse(repo_root, f"refs/remotes/{remote}/{trunk}")
    if known is not None and _is_ancestor(repo_root, trunk_sha, known):
        return _mk(True, _moved_reason(remote, trunk, branch), branch, branch_sha, trunk_sha, merges=True)
    return _mk(
        False,
        _local_trunk_refusal(
            trunk, branch,
            "assess made no fetch — it answers by the trunk tip known locally, "
            "and a landing fetches the tip and decides again",
        ),
        branch, branch_sha, trunk_sha,
    )


def _stored_record(repo_root, sha):
    try:
        return gate.load_record(gate.git_common_dir(repo_root), sha)
    except gate.RecordError:
        return None


def _smoke_status(repo_root, assessment: Assessment) -> str:
    """One line on the stored smoke record against the LOCAL remote-tracking ref.

    Reads local state only (no fetch, no sandbox, no write), so `--check` stays the cheap,
    side-effect-free probe hook-resolution-reminder.py relies on."""
    try:
        tip = gate.resolve_commit(repo_root, f"refs/remotes/{assessment.remote}/{assessment.trunk}")
        sha = assessment.branch_sha
        if not gate.gate_applies(repo_root, tip, sha):
            return "SMOKE-STATUS: not required (repository has no instruction sandbox)"
        paths = gate.changed_paths(repo_root, tip, sha)
        decision = gate.decide(paths, True, _stored_record(repo_root, sha), sha, tip)
    except gate.GateError as exc:
        return gate.defuse(f"SMOKE-STATUS: unknown ({gate.one_line(exc, 200)})")
    if decision.kind == gate.NOT_REQUIRED:
        return f"SMOKE-STATUS: not required ({decision.reason})"
    if decision.allowed:
        return f"SMOKE-STATUS: admitted ({gate.short(sha)}: {decision.reason})"
    return gate.defuse(
        f"SMOKE-STATUS: pending ({decision.reason}); landing runs the smoke, "
        f"or run: {gate.RUN_COMMAND} --ref {assessment.branch}"
    )


def _suite_status(repo_root, assessment: Assessment) -> str:
    """One line on the stored suite record against the LOCAL remote-tracking ref; local state only."""
    try:
        tip = gate.resolve_commit(repo_root, f"refs/remotes/{assessment.remote}/{assessment.trunk}")
        return suite_gate.suite_status(repo_root, assessment.branch_sha, tip).replace("SUITE:", "SUITE-STATUS:", 1)
    except gate.GateError as exc:
        return gate.defuse(f"SUITE-STATUS: unknown ({gate.one_line(exc, 200)})")


def _report_check(repo_root, assessment: Assessment) -> int:
    if not assessment.ok:
        print(f"NOT-LANDABLE: {assessment.reason}")
        return 2
    print(
        f"LANDABLE: {assessment.branch} -> {assessment.trunk} via "
        f"{assessment.remote} ({assessment.reason})"
    )
    for cmd in assessment.commands():
        print(f"  {cmd}")
    print(_smoke_status(repo_root, assessment))
    print(_suite_status(repo_root, assessment))
    return 0


# The names of the event a continued landing answers and of its three stops.
MOVED_TRUNK = "the trunk moved after its tip was fetched"
STOP_CONFLICT = "the trunk cannot be merged without a conflict"
STOP_GATE = "a gate failed on the merged tree"
STOP_MOVES = "the trunk moved more often than --supervise-attempts allows"


def _fetch_tip(repo_root, assessment: Assessment):
    """Fetch the remote tip once for both gates. Returns (refusal, tip); both gates bind their
    records to the tip. A tip the candidate lacks is not a refusal: _merge_moved_trunk merges it."""
    remote, trunk = assessment.remote, assessment.trunk
    try:
        return None, gate.fetch_remote_tip(repo_root, remote, trunk)
    except gate.GateError as exc:
        return f"cannot fetch the remote tip: {gate.one_line(exc, 400)}", None


def _local_trunk_orphaned(repo_root, assessment: Assessment, tip):
    """The refusal a landing reads right after its fetch, before any merge and any gate:
    the local trunk ref holds a commit neither the branch nor the fetched tip holds
    (the landing ends by moving that ref and must not move it away from a commit that
    no reference would then hold). A local trunk ref contained in the branch, or one
    the fetched tip holds, is a moved trunk the landing continues by merging."""
    trunk_sha = assessment.trunk_sha
    if trunk_sha is None or _is_ancestor(repo_root, trunk_sha, assessment.branch_sha):
        return None
    if _is_ancestor(repo_root, trunk_sha, tip):
        return None
    return _local_trunk_refusal(
        assessment.trunk, assessment.branch,
        "decided against the fetched trunk tip right after the fetch",
    )


def _merge_moved_trunk(repo_root, assessment: Assessment, tip):
    """Merge the fetched trunk tip into the candidate by git's object commands alone.

    Returns (assessment, line, refusal). The merge is a commit on the candidate and the tip, written
    by `git merge-tree --write-tree` and `git commit-tree`: no working tree, index or reference is
    touched, the branch ref stays where it is, and the gates judge this commit and the push lands
    it in place of the candidate. Its dates are pinned to the candidate's, so the same branch and
    trunk give the same commit and the gate records stored for it serve a later start."""
    remote, trunk, branch, sha = (
        assessment.remote, assessment.trunk, assessment.branch, assessment.branch_sha
    )
    if gate.is_ancestor(repo_root, tip, sha):
        return assessment, None, None
    merged = _git(["merge-tree", "--write-tree", sha, tip], repo_root)
    if merged.returncode != 0:
        if merged.returncode != 1:
            return (
                assessment, None,
                f"[land-branch] {remote}/{trunk} {gate.short(tip)} could not be merged into {branch!r}: "
                f"git merge-tree exited {merged.returncode}: {gate.one_line(merged.stderr, 200)}",
            )
        where = "; ".join(gate.one_line(line, 120) for line in merged.stdout.splitlines()[1:3])
        return (
            assessment, None,
            f"[land-branch] STOP ({STOP_CONFLICT}): {remote}/{trunk} {gate.short(tip)} cannot be "
            f"merged into {branch!r} ({where or 'a conflict'}); nothing was merged or pushed",
        )
    date = _git(["show", "-s", "--format=%cI", sha], repo_root).stdout.strip()
    env = {
        **flake_list.shared.clean_env(), **suite_gate.GIT_IDENTITY,
        "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date,
    }
    commit = _git(
        ["commit-tree", "--no-gpg-sign", merged.stdout.splitlines()[0],
         "-p", sha, "-p", tip, "-m", f"Merge {remote}/{trunk} into {branch}"],
        repo_root, env=env,
    )
    if commit.returncode != 0:
        return (
            assessment, None,
            f"[land-branch] {remote}/{trunk} {gate.short(tip)} could not be merged into {branch!r}: "
            f"git commit-tree exited {commit.returncode}: {gate.one_line(commit.stderr, 200)}",
        )
    merge_sha = commit.stdout.strip()
    line = (
        f"[land-branch] merged {remote}/{trunk} {gate.short(tip)} into {branch!r} by references "
        f"({gate.short(merge_sha)}); the branch stays at {gate.short(sha)}"
    )
    return replace(assessment, branch_sha=merge_sha), line, None


def _trunk_moved_since(repo_root, assessment: Assessment, tip) -> bool:
    """The remote trunk is no longer at the tip this start fetched, merged and judged."""
    try:
        return gate.fetch_remote_tip(repo_root, assessment.remote, assessment.trunk) != tip
    except gate.GateError:
        return False


def _stopped_by_moved_trunk(assessment: Assessment, tip) -> int:
    print(
        f"[land-branch] {MOVED_TRUNK}: {assessment.remote}/{assessment.trunk} is no longer at "
        f"{gate.short(tip)} and nothing was pushed. Each start of the landing merges the trunk "
        f"once, so start the landing again.", file=sys.stderr,
    )
    return 2


def _smoke_gate(repo_root, assessment: Assessment, tip, timeout_s, waiver, runner, model=None):
    """The pre-push smoke gate. Returns (None, line) when landing may proceed, else (reason, None).

    Decides through the library on the fetched tip: not required, a stored admitted record,
    or a fresh smoke run."""
    remote, trunk, sha = assessment.remote, assessment.trunk, assessment.branch_sha
    try:
        if not gate.gate_applies(repo_root, tip, sha):
            return None, "SMOKE: not required (repository has no instruction sandbox)"
        paths = gate.changed_paths(repo_root, tip, sha)
        if not gate.touches_surface(paths):
            return None, "SMOKE: not required (diff touches only exempt paths)"
        stored = gate.record_for_model(_stored_record(repo_root, sha), model)
        decision = gate.decide(paths, True, stored, sha, tip)
        if decision.allowed:
            return None, _admitted_line(sha, stored, "stored record")
        if waiver is not None and _waivable_stored(stored, sha, tip):
            _, stored = gate.waive_record(repo_root, sha, waiver)
            admitted, reason = gate.record_admits(stored, sha, tip)
            if not admitted:
                return f"instruction smoke gate: {reason}", None
            return None, _admitted_line(sha, stored, "stored record")
        outcome = gate.run_smoke(
            repo_root, ref=sha, remote=remote, trunk=trunk,
            timeout_s=timeout_s, waiver=waiver, runner=runner, model=model,
        )
    except gate.GateError as exc:
        return f"instruction smoke gate: {gate.one_line(exc, 400)}", None
    if not outcome.admitted:
        kept = f"; sandbox kept at {outcome.sandbox_root}" if outcome.sandbox_root else ""
        note = f"; {outcome.waiver_note}" if outcome.waiver_note else ""
        return (
            f"instruction smoke gate: {outcome.record['result']} for {gate.short(sha)}: "
            f"{outcome.reason}{note} (record {outcome.record_path}{kept})",
            None,
        )
    return None, _admitted_line(sha, outcome.record, "ran", outcome.record_path)


def _fold_flaky_journal(repo_root, assessment: Assessment, tip):
    """Count the machine-local flaky journal into scripts/tests/flaky.toml as one commit on the candidate.

    Returns (assessment, line): the assessment whose ``branch_sha`` is that commit (the branch ref is
    not moved; the commit is what the gates judge and the push lands), or the unchanged one when
    nothing is pending or the landing needs no suite (a memory/docs-only landing stays exempt: the fold
    would add a file the exemption does not cover). A journal that cannot be folded never holds a landing."""
    remote, trunk = assessment.remote, assessment.trunk
    try:
        if suite_gate.landing_scope(repo_root, tip, assessment.branch_sha)[0] != suite_gate.REQUIRED:
            return assessment, None
        journal = flake_list.journal_path(gate.git_common_dir(repo_root))
        flake_list.drop_landed(repo_root, journal, f"{remote}/{trunk}")
        folded = flake_list.fold(repo_root, journal, assessment.branch_sha, suite_gate.GIT_IDENTITY)
    except Exception as exc:  # noqa: BLE001 — the fold is bookkeeping; the gates still judge the candidate
        return assessment, (f"[land-branch] WARNING: flaky journal not folded ({type(exc).__name__}: "
                            f"{gate.one_line(exc, 300)}); the landing goes on without it")
    if folded is None:
        return assessment, None
    lines = [f"[land-branch] folded {len(folded.entry_ids)} flaky-test journal entr"
             f"{'y' if len(folded.entry_ids) == 1 else 'ies'} into {flake_list.LIST_PATH} ({gate.short(folded.sha)})"]
    lines += [f"[land-branch] {line}" for line in flake_list.due_lines(folded.table)]
    return replace(assessment, branch_sha=folded.sha), "\n".join(lines)


def _suite_gate(repo_root, assessment: Assessment, tip, timeout_s, waiver, runner):
    """The pre-land suite gate. Returns (None, line) when landing may proceed, else (reason, None).

    Any exception refuses: a gate that crashed must not admit a landing."""
    sha = assessment.branch_sha
    try:
        if waiver is not None and _waivable_suite_record(repo_root, sha, tip):
            suite_gate.waive_record(repo_root, sha, waiver)
            decision = suite_gate.landing_decision(repo_root, sha, tip)
        else:
            decision = suite_gate.evaluate_landing(
                repo_root, assessment.branch_sha, tip, runner=runner, timeout_s=timeout_s, waiver=waiver,
                tip_reader=lambda: gate.fetch_remote_tip(repo_root, assessment.remote, assessment.trunk),
            )
    except Exception as exc:  # noqa: BLE001 — a crashed gate refuses rather than admits
        return f"suite gate: {gate.one_line(exc, 400)}", None
    if not decision.admitted:
        return f"suite gate: {decision.line.removeprefix('SUITE: ')}", None
    return None, decision.line


def _waivable_suite_record(repo_root, sha, tip):
    """A stored UNAVAILABLE suite record, unwaived, of this candidate on the live tip, for a
    landing that needs the suite: waive it in place instead of rerunning a suite that already
    could not run."""
    if suite_gate.landing_scope(repo_root, tip, sha)[0] != suite_gate.REQUIRED:
        return False
    stored = suite_gate.candidate_record(gate.git_common_dir(repo_root), sha)
    return (
        isinstance(stored, dict)
        and stored.get("status") == suite_gate.UNAVAILABLE
        and stored.get("waiver") is None
        and stored.get("candidate_sha") == sha
        and stored.get("sandbox_core_sha") == sha
        and stored.get("base_sha") == tip
    )


def _admitted_line(sha, record, how, record_path=None):
    """The one admitted-outcome line; always starts `SMOKE: admitted` so a reader can grep it."""
    line = f"SMOKE: admitted {gate.short(sha)} ({gate.admission_summary(record)}; {how})"
    return f"{line} record {record_path}" if record_path else line


def _waivable_stored(stored, sha, tip):
    """A stored UNAVAILABLE record, unwaived, of this candidate on the live tip: waive it in
    place instead of repeating the live launch that already could not run."""
    return (
        isinstance(stored, dict)
        and stored.get("result") == gate.UNAVAILABLE
        and stored.get("waiver") is None
        and stored.get("candidate_sha") == sha
        and stored.get("sandbox_core_sha") == sha
        and stored.get("base_sha") == tip
    )


def _worktree_for_branch(repo_root, branch):
    """Path of the linked worktree that has `branch` checked out, or None.

    Parses `git worktree list --porcelain` into per-worktree records and
    returns the first whose branch matches. Any failure -> None (cleanup then
    falls back to a direct `git branch -D`)."""
    proc = _git(["worktree", "list", "--porcelain"], repo_root)
    if proc.returncode != 0:
        return None
    path = None
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line.startswith("branch "):
            ref = line[len("branch "):]
            if ref == f"refs/heads/{branch}" and path is not None:
                return path
    return None


def _cleanup_local_branch(repo_root, branch):
    """Remove the landed branch's linked worktree (if any, clean-only) and its
    local ref. Best-effort: any refusal is a WARNING and never changes the exit
    code — the landing itself already succeeded and the leftover is visible to
    the resolution-reminder probe."""
    wt = _worktree_for_branch(repo_root, branch)
    if wt is not None and os.path.realpath(wt) == os.path.realpath(repo_root):
        # The branch is checked out in the invocation repo itself: git would
        # refuse to delete it, and we must not remove the caller's own worktree.
        print(
            f"[land-branch] WARNING: {branch!r} is checked out in this repo; "
            f"leaving the local branch (delete it after switching away).",
            file=sys.stderr,
        )
        return
    if wt is not None:
        remove = _git(["worktree", "remove", wt], repo_root)
        if remove.returncode != 0:
            print(
                f"[land-branch] WARNING: could not remove worktree {wt} "
                f"(dirty?; manually: git worktree remove {wt}); leaving the "
                f"local branch {branch!r}:\n{remove.stderr.strip()}",
                file=sys.stderr,
            )
            return
        print(f"[land-branch] removed worktree {wt}")

    delete_local = _git(["branch", "-D", branch], repo_root)
    if delete_local.returncode == 0:
        print(f"[land-branch] deleted local branch {branch}")
    else:
        print(
            f"[land-branch] WARNING: could not delete local branch {branch} "
            f"(manually: git branch -D {branch}):\n{delete_local.stderr.strip()}",
            file=sys.stderr,
        )


def _canonical_agentctl_cli() -> Path:
    """agentctl-cli.py in the main checkout of the repository holding this script: the
    copy that outlives a linked worktree, so a printed manual command stays runnable."""
    proc = _git(["rev-parse", "--show-toplevel", "--path-format=absolute", "--git-common-dir"],
                AGENTCTL_CLI.parent)
    lines = proc.stdout.split("\n")
    if proc.returncode != 0 or len(lines) < 2:
        return AGENTCTL_CLI
    toplevel, common_dir = Path(lines[0]), Path(lines[1])
    try:
        return common_dir.parent / AGENTCTL_CLI.relative_to(toplevel)
    except ValueError:
        return AGENTCTL_CLI


def _run_engine(argv) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(os.environ.get(ENGINE_CLI) or AGENTCTL_CLI), *argv],
                          capture_output=True, text=True)


def _hand_over(record, session, stages) -> bool:
    """Run the engine's record-landing for every stage with the complete record; on any
    stage the engine does not take, print the manual command and return False."""
    pushed = record.pushed()
    ok = True
    for stage in stages:
        argv = ["record-landing", "--session", session, "--stage", str(stage),
                "--head", pushed["commit"], "--base", pushed["trunk_tip"],
                "--landing-record", str(record.path)]
        proc = _run_engine(argv)
        if proc.returncode == 0:
            print(f"[land-branch] handed the landing record of stage {stage} to session {session}")
            continue
        ok = False
        manual = shlex.join(["python3", str(_canonical_agentctl_cli()), *argv])
        print(
            f"[land-branch] the engine did not take the landing record of stage {stage} "
            f"in session {session} (branch kept; manually: {manual}):\n"
            f"{(proc.stdout + proc.stderr).strip()}",
            file=sys.stderr,
        )
    return ok


def _delete_remote_branch(repo_root, remote, branch) -> bool:
    deleted = _git(["push", remote, "--delete", branch], repo_root)
    if deleted.returncode == 0:
        print(f"[land-branch] deleted {remote}/{branch}")
        return True
    print(
        f"[land-branch] WARNING: could not delete {remote}/{branch} "
        f"(manually: git push {remote} --delete {branch}):\n{deleted.stderr.strip()}",
        file=sys.stderr,
    )
    return False


def _remove_branch(repo_root, remote, branch) -> None:
    """Remove the remote and the local branch once the engine took their landing record."""
    _delete_remote_branch(repo_root, remote, branch)
    _cleanup_local_branch(repo_root, branch)


def _end_start(record, exit_code, session, stages, branch_to_remove=None) -> int:
    """Close the record with the exit code of the last attempt. A start that names a
    session and pushed hands the record to the engine next; the branch, given as
    (repository, remote, branch) or left out, is removed when the engine took the
    record for every stage."""
    record.append("end", time=landing_record.now(), exit_code=exit_code)
    if session is not None and record.pushed() is not None:
        if _hand_over(record, session, stages) and branch_to_remove is not None:
            _remove_branch(*branch_to_remove)
    return exit_code


def _move_local_trunk(repo_root, trunk, sha) -> tuple[bool, str]:
    """Move the local trunk ref to the commit pushed. Returns (moved, line to print).

    The ref is read again here, right before the move: it may have changed while the
    gates ran, and it is moved only from a commit the pushed commit contains, so a
    local commit made on the trunk during the landing stays where a reference holds
    it. A ref that cannot be read is not checked: the move is attempted and git decides.
    `git branch -f` stays the moving command so that a trunk checked out in a working
    tree is still refused (see --remote-only); `git update-ref` would move it under
    that tree."""
    held = _rev_parse(repo_root, trunk)
    if held is not None and not _is_ancestor(repo_root, held, sha):
        return False, (
            f"[land-branch] WARNING: local {trunk} was not moved to {gate.short(sha)}: it is at "
            f"{gate.short(held)} now, a commit the pushed one does not contain, because it moved "
            f"while the landing ran. It is left where it is. To move it, save that commit first "
            f"(git branch <name> {gate.short(held)}), then: git branch -f {trunk} {sha}"
        )
    moved = _git(["branch", "-f", trunk, sha], repo_root)
    if moved.returncode == 0:
        return True, f"[land-branch] local {trunk} fast-forwarded to {sha}"
    return False, (
        f"[land-branch] WARNING: could not fast-forward local {trunk} "
        f"(manually: git branch -f {trunk} {sha}):\n{moved.stderr.strip()}"
    )


def _do_land(repo_root, assessment: Assessment, smoke_timeout=gate.DEFAULT_TIMEOUT_S,
             smoke_waiver=None, runner=None, smoke_model=None, session=None, stages=(),
             suite_timeout=None, suite_waiver=None, suite_runner=None, record=None) -> int:
    if not assessment.ok:
        print(f"NOT-LANDABLE: {assessment.reason}", file=sys.stderr)
        return 2

    remote, branch, trunk, sha = (
        assessment.remote, assessment.branch, assessment.trunk, assessment.branch_sha
    )
    began = time.perf_counter()
    _emit_landing("start", session, {"branch": branch, "tip": sha, "trunk": trunk, "remote": remote})

    refusal, remote_tip = _fetch_tip(repo_root, assessment)
    merged_line = None
    if refusal is None:
        refusal = _local_trunk_orphaned(repo_root, assessment, remote_tip)
    if refusal is None:
        assessment, merged_line, refusal = _merge_moved_trunk(repo_root, assessment, remote_tip)
        if merged_line:
            print(merged_line)
    if refusal is None:
        assessment, fold_line = _fold_flaky_journal(repo_root, assessment, remote_tip)
        sha = assessment.branch_sha
        if fold_line:
            print(fold_line)
        suite_began = time.perf_counter()
        refusal, suite_line = _suite_gate(repo_root, assessment, remote_tip, suite_timeout, suite_waiver, suite_runner)
        _emit_landing("suite_gate", session, {
            "branch": branch, "tip": sha, "outcome": "refused" if refusal else "passed",
            "duration_s": round(time.perf_counter() - suite_began, 3)})
    if refusal is None:
        print(suite_line)
        refusal, smoke_line = _smoke_gate(
            repo_root, assessment, remote_tip, smoke_timeout, smoke_waiver, runner, smoke_model
        )
    if refusal is not None:
        # A failed fetch has no tip to compare: it is refused by its own reason below.
        if remote_tip is not None and _trunk_moved_since(repo_root, assessment, remote_tip):
            return _stopped_by_moved_trunk(assessment, remote_tip)
        if merged_line:
            refusal = (
                f"[land-branch] STOP ({STOP_GATE}): {gate.short(sha)}: {refusal}; nothing was pushed"
            )
        print(gate.defuse(f"NOT-LANDABLE: {refusal}"), file=sys.stderr)
        return 2
    print(smoke_line)

    push_began = time.perf_counter()
    push_landing = _git(["push", remote, f"{sha}:{trunk}"], repo_root)
    _emit_landing("attempt", session, {
        "branch": branch, "tip": sha, "outcome": "pushed" if push_landing.returncode == 0 else "failed",
        "duration_s": round(time.perf_counter() - push_began, 3)})
    if push_landing.returncode != 0 and _trunk_moved_since(repo_root, assessment, remote_tip):
        return _stopped_by_moved_trunk(assessment, remote_tip)
    if push_landing.returncode != 0:
        print(
            f"[land-branch] push {branch}:{trunk} to {remote} FAILED (nothing else "
            f"attempted):\n{push_landing.stderr.strip()}",
            file=sys.stderr,
        )
        return 3
    for line in push_landing.stderr.splitlines():
        if line.startswith("pre-push:"):
            print(line)
    print(f"[land-branch] pushed {branch} -> {remote}/{trunk} ({sha})")

    if record is not None:
        record.append("pushed", attempt=record.attempts_started(), commit=sha,
                      parents=_git(["rev-parse", sha + "^@"], repo_root).stdout.split(),
                      trunk_tip=remote_tip)

    # A session is named: the branch stays until the engine takes the record of the start.
    keep_branch = assessment.keep_branch or session is not None

    # delete_ok / branch_f_ok are the two landing-critical steps that gate the
    # exit code (3 on failure). Worktree + local-branch cleanup below never
    # affects the exit code — see the module docstring's exit-code asymmetry.
    delete_ok = True
    if not keep_branch:
        delete_ok = _delete_remote_branch(repo_root, remote, branch)

    branch_f_ok = True
    if not assessment.remote_only:
        branch_f_ok, line = _move_local_trunk(repo_root, trunk, sha)
        print(line, file=sys.stdout if branch_f_ok else sys.stderr)

    if not keep_branch:
        _cleanup_local_branch(repo_root, branch)

    if delete_ok and branch_f_ok:
        _emit_landing("landed", session, {
            "branch": branch, "tip": sha, "pushed_head": sha, "fetched_base": remote_tip,
            "duration_s": round(time.perf_counter() - began, 3)})
        print(f"[land-branch] landed {branch} onto {trunk} ({sha})")
        return 0
    return 3


# ── --supervise: detached landing with retry-on-transient ───────────────────
#
# A landing behind a saturated machine-wide test-slot queue waits for hours,
# which no foreground or harness-tracked process survives (session end,
# compaction, background-task runtime caps). The supervisor below runs the
# SAME script as a child, detached from this process tree via a double fork,
# and retries the child only while its refusal is transient — the refusals a
# saturated machine produces for hours (slot-queue expiry, an UNAVAILABLE gate
# record). A start that ended because the trunk moved after its tip was
# fetched repeats too, since each start merges the trunk once; after
# --supervise-attempts starts the supervisor gives up and names that stop.
# Any other failure (exit 2 structural refusal, git failure) stops the
# supervisor at once for a human to judge: a conflict and a failing gate do
# not mend on a retry.
#
# One KILL is environmental too: earlyoom, this machine's memory watchdog,
# SIGTERMs python3 processes the moment MemAvailable runs out (proof:
# 2026-12-10 22:09 — a queued waiter died rc 143, `test slots: waiting` its
# last line, while the bash around it survived; 2026-12-12 — five kills in
# one day, two of them minutes after launch, far from any queue). A child
# killed that way retries like a slot-queue expiry. Every child-side SIGTERM
# counts, whatever phase it lands in: nothing in this pipeline ever sends
# SIGTERM to the child (real refusals arrive as exit 2 with text, gates use
# inner timeouts), and a human aborts a landing by signalling the printed
# SUPERVISOR handle, not the anonymous child. A SIGKILL (-9) stays
# structural: the machine that ignores a served SIGTERM or an OOM-killer's
# direct kill means it, and relaunching into it is futile.

TRANSIENT_REFUSALS = (
    "no test slots came free",  # test_slots.SlotWaitExpired
    "UNAVAILABLE",              # smoke/suite gate records on external conditions
)


def _is_transient_refusal(output: str) -> bool:
    return any(marker in output for marker in TRANSIENT_REFUSALS)


def _is_moved_trunk_refusal(output: str) -> bool:
    return MOVED_TRUNK in output


def _is_earlyoom_collateral(rc: int, output: str) -> bool:
    """The child died by SIGTERM — earlyoom's collateral in any phase
    (subprocess reports the signal as a negative rc; a shell would report
    128+15=143). `output` is kept for the call signature; the phase no
    longer matters, because nothing legitimate in this tree SIGTERMs the
    child."""
    return rc == -15 or rc == 143


def _supervise_paths(branch) -> tuple[Path, Path, str]:
    """State/log paths, named after the branch of the start."""
    slug = "".join(c if c.isalnum() or c in "._-" else "-" for c in branch)
    return Path(f"/tmp/land-{slug}.state"), Path(f"/tmp/land-{slug}.log"), branch


def _landing_argv(args, branch=None) -> list[str]:
    """Child argv for the landing itself — everything except the supervise flags. `branch` is
    the branch the launcher resolved when none was given: named in the argv, it makes every
    attempt of the start land the branch whose record is handed to the engine and that is
    removed after the handover."""
    argv = ["-C", args.repo_dir, "--trunk", args.trunk, "--remote", args.remote]
    if args.branch is not None:
        argv += ["--branch", args.branch]
    elif branch is not None:
        argv += ["--branch", branch]
    if args.remote_only:
        argv.append("--remote-only")
    if args.keep_branch:
        argv.append("--keep-branch")
    if args.smoke_waiver is not None:
        argv += ["--smoke-waiver", args.smoke_waiver]
    if args.smoke_model is not None:
        argv += ["--smoke-model", args.smoke_model]
    if args.suite_waiver is not None:
        argv += ["--suite-waiver", args.suite_waiver]
    if args.suite_timeout is not None:
        argv += ["--suite-timeout", str(args.suite_timeout)]
    if args.session is not None:
        argv += ["--session", args.session]
        argv += [f"--stage={s}" for s in args.stage]
    # The child re-runs the smoke with the same explicit timeout the caller
    # chose, never the (possibly longer-waiting) default.
    argv += ["--smoke-timeout", str(args.smoke_timeout)]
    return argv


def _landing_env(record=None) -> dict[str, str]:
    """The child tree's environment: inherited, plus unbuffered stdio and, for one
    attempt of a recorded start, the record it writes to.

    A directly SIGTERM'd python loses its block buffer — the capture then
    reads empty and the retry predicates below go blind (proven 2026-12-12
    12:24: earlyoom shot a queued landing child; 46 minutes of work captured
    as zero bytes). PYTHONUNBUFFERED propagates to every descendant, so the
    queue-wait lines are in the pipe the moment they print."""
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    if record is not None:
        env[ATTEMPT_OF] = str(record.path)
    return env


def _spawn_landing(argv, log_file, env) -> tuple[int, str]:
    """Run one landing attempt, capturing its combined output into log_file."""
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), *argv],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env=env,
    )
    output = proc.stdout or ""
    with open(log_file, "a", encoding="utf-8") as fh:
        fh.write(output)
    return proc.returncode, output


def _run_supervised(argv, state_path, log_path, attempts, retry_sleep_s, *,
                    spawn=_spawn_landing, sleep=time.sleep, record=None, repo_dir=".") -> int:
    """The supervisor loop: it runs the attempts and holds them in the record of the start.
    Test seams: spawn and sleep are injectable."""
    def state(status: str) -> None:
        state_path.write_text(
            f"status={status} supervisor_pid={os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n"
        )

    state("STARTING")
    for attempt in range(1, attempts + 1):
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n=== attempt {attempt} start {time.strftime('%Y-%m-%dT%H:%M:%S%z')} ===\n")
        if record is not None:
            record.append("attempt_start", attempt=attempt, time=landing_record.now(),
                          free_bytes=landing_record.free_bytes(repo_dir))
        rc, output = spawn(argv, log_path, _landing_env(record))
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"\n=== attempt {attempt} exit {rc} {time.strftime('%Y-%m-%dT%H:%M:%S%z')} ===\n")
        if record is not None:
            record.append("attempt_end", attempt=attempt, time=landing_record.now(),
                          exit_code=rc, lines=output.splitlines())
        if rc == 0:
            state("LANDED")
            return 0
        moved = _is_moved_trunk_refusal(output)
        if not (moved or _is_transient_refusal(output) or _is_earlyoom_collateral(rc, output)):
            state("FAILED")
            return 1
        if attempt < attempts:
            state("RETRYING")
            sleep(retry_sleep_s)
        elif moved:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(
                    f"\n[land-branch] STOP ({STOP_MOVES}): {attempts} starts were made and "
                    f"{MOVED_TRUNK} at the last of them (--supervise-attempts {attempts}); "
                    f"nothing was pushed.\n"
                )
            state("GAVE_UP")
            return 2
    state("GAVE_UP")
    return 2


def _supervise_main(args) -> int:
    """Double-fork into a detached supervisor; the foreground returns at once. A start made in
    no repository, or that names no branch while none is checked out, is refused here on exit 2:
    every attempt lands the one branch this launcher resolves."""
    if _repository_root(args.repo_dir) is None:
        return 2
    # Resolved before the record and the attempts, so that the steps between the last attempt
    # and the last line of the record are writes alone.
    landed, refusal = _resolve_branch(args.repo_dir, args.branch)
    if refusal is not None:
        print(f"NOT-LANDABLE: {refusal}", file=sys.stderr)
        return 2
    state_path, log_path, branch = _supervise_paths(landed)
    attempts = max(1, args.supervise_attempts)
    retry_sleep_s = max(0, args.supervise_retry_sleep)
    log_path.touch()
    branch_to_remove = None if args.keep_branch else (args.repo_dir, args.remote, landed)
    argv = _landing_argv(args, landed)

    record = landing_record.Record(landing_record.new_path(branch))
    record.append("start", time=landing_record.now(), options=vars(args))

    pid = os.fork()
    if pid == 0:  # intermediate child: one session, then fork again and exit
        try:
            os.setsid()
            pid2 = os.fork()
            if pid2 > 0:
                os._exit(0)
            # grandchild: the detached supervisor
            os.umask(0o077)
            log_fd = os.open(log_path, os.O_WRONLY | os.O_APPEND)
            os.dup2(log_fd, 1)
            os.dup2(log_fd, 2)
            if log_fd > 2:
                os.close(log_fd)
            devnull = os.open(os.devnull, os.O_RDONLY)
            os.dup2(devnull, 0)
            try:
                rc = _run_supervised(argv, state_path, log_path, attempts, retry_sleep_s,
                                     record=record, repo_dir=args.repo_dir)
                rc = _end_start(record, rc, args.session, args.stage, branch_to_remove)
            except BaseException:
                rc = 1
            os._exit(rc)
        except BaseException:
            os._exit(1)
    # parent (and the intermediate child, which exits immediately after its
    # own fork): reap the intermediate child, print the handles, return.
    os.waitpid(pid, 0)
    print(f"[land-branch] detached supervisor for {branch}: state {state_path}, log {log_path}")
    print(f"[land-branch] wait with: bash scripts/wait-for-pid.sh $(sed -n "
          f"'s/.*supervisor_pid=\\([0-9]*\\).*/\\1/p' {state_path} | head -1)")
    print(f"[land-branch] landing record {record.path}")
    return 0


def main(argv=None, *, runner=None, suite_runner=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("-C", dest="repo_dir", default=".", help="run as if started in DIR")
    parser.add_argument("--branch", default=None, help="branch to land (default: current branch)")
    parser.add_argument("--trunk", default="main", help="trunk branch to land onto (default: main)")
    parser.add_argument("--remote", default="origin", help="remote name (default: origin)")
    parser.add_argument(
        "--check", action="store_true", help="report landability only; make no changes"
    )
    parser.add_argument(
        "--remote-only", action="store_true",
        help="skip the local `git branch -f <trunk>` step (for a trunk that is "
             "checked out or pinned under other WIP; the caller advances local "
             "trunk with a later `git pull --ff-only`)",
    )
    parser.add_argument(
        "--keep-branch", action="store_true",
        help="skip all branch deletion (remote branch, worktree, local branch)",
    )
    parser.add_argument(
        "--smoke-waiver", metavar="REASON", default=None,
        help="admit an UNAVAILABLE live launch of the instruction smoke, recording REASON",
    )
    parser.add_argument(
        "--smoke-timeout", type=int, default=gate.DEFAULT_TIMEOUT_S, metavar="SECONDS",
        help="seconds allowed for the live launch of the instruction smoke "
             f"(default: {gate.DEFAULT_TIMEOUT_S})",
    )
    parser.add_argument(
        "--smoke-model", metavar="ALIAS", default=None,
        help=f"protocol label for the instruction smoke loopback fixture (default: {gate.DEFAULT_MODEL}); "
             "a stored record of another model is reused only when it passed",
    )
    parser.add_argument(
        "--suite-waiver", metavar="REASON", default=None,
        help="admit an UNAVAILABLE run of the pre-land suite gate, recording REASON (never a FAIL)",
    )
    parser.add_argument(
        "--suite-timeout", type=int, default=None, metavar="SECONDS",
        help=f"seconds allowed for each suite run (default: config.md {suite_gate.CONFIG_KEY}, "
             f"{suite_gate.DEFAULT_TIMEOUT_S})",
    )
    parser.add_argument(
        "--session", default=None,
        help="agentctl session whose landed check the landing proves (needs --stage)",
    )
    parser.add_argument(
        "--stage", type=int, action="append", default=[],
        help="delivered_stage to record the landing for (repeatable; needs --session)",
    )
    parser.add_argument(
        "--supervise", action="store_true",
        help="run the landing detached from this process tree, retrying only "
             "transient refusals (slot-queue expiry, UNAVAILABLE records) and a start that "
             "ended because the trunk moved after its tip was fetched (the trunk is then "
             "merged, never rebased); a landing stops when the trunk cannot be merged "
             "without a conflict, when a gate failed on the merged tree, or when the trunk "
             "moved more often than --supervise-attempts allows; "
             "status in /tmp/land-<branch>.state, output in /tmp/land-<branch>.log",
    )
    parser.add_argument(
        "--supervise-attempts", type=int, default=3, metavar="N",
        help="attempts a --supervise landing makes before GAVE_UP (default: 3)",
    )
    parser.add_argument(
        "--supervise-retry-sleep", type=int, default=300, metavar="SECONDS",
        help="seconds a --supervise landing sleeps between attempts (default: 300)",
    )
    args = parser.parse_args(argv)
    if (args.session is None) != (not args.stage):
        print("[land-branch] --session and --stage go together: give both or neither",
              file=sys.stderr)
        return 2
    if args.supervise:
        if args.check:
            print("[land-branch] --supervise runs a landing; --check only reports one",
                  file=sys.stderr)
            return 2
        return _supervise_main(args)

    repo_root = _repository_root(args.repo_dir)
    if repo_root is None:
        return 2

    assessment = assess(
        repo_root, args.branch, args.trunk, args.remote,
        remote_only=args.remote_only, keep_branch=args.keep_branch,
        defer_moved_trunk=not args.check,
    )

    if args.check:
        return _report_check(repo_root, assessment)

    def landing(record) -> int:
        return _do_land(
            repo_root, assessment,
            smoke_timeout=args.smoke_timeout, smoke_waiver=args.smoke_waiver, runner=runner,
            smoke_model=args.smoke_model, session=args.session, stages=args.stage,
            suite_timeout=args.suite_timeout, suite_waiver=args.suite_waiver, suite_runner=suite_runner,
            record=record,
        )

    attempt_of = os.environ.get(ATTEMPT_OF)
    if attempt_of is not None:
        return landing(landing_record.Record(Path(attempt_of)))

    record = landing_record.Record(landing_record.new_path(args.branch or assessment.branch or "current"))
    print(f"[land-branch] landing record {record.path}")
    record.append("start", time=landing_record.now(), options=vars(args))
    exit_code = _attempt(record, args.repo_dir, lambda: landing(record))
    kept = assessment.keep_branch or assessment.branch is None
    return _end_start(record, exit_code, args.session, args.stage,
                      (repo_root, assessment.remote, assessment.branch) if not kept else None)


class _Printed:
    """One stream of an attempt, kept while what is printed to it goes on to the stream."""

    def __init__(self, stream, chunks: list):
        self._stream, self._chunks = stream, chunks

    def write(self, text):
        self._chunks.append(text)
        self._stream.write(text)

    def flush(self):
        self._stream.flush()


def _attempt(record, repo_dir, run) -> int:
    """One attempt of a start, held in the record of the start: the free space read
    right before it starts, then its exit code and the lines it printed."""
    chunks = []
    record.append("attempt_start", attempt=record.attempts_started() + 1, time=landing_record.now(),
                  free_bytes=landing_record.free_bytes(repo_dir))
    with contextlib.redirect_stdout(_Printed(sys.stdout, chunks)), \
            contextlib.redirect_stderr(_Printed(sys.stderr, chunks)):
        exit_code = run()
    record.append("attempt_end", attempt=record.attempts_started(), time=landing_record.now(),
                  exit_code=exit_code, lines=[line for chunk in chunks for line in chunk.splitlines()])
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
