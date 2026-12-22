# Reboot recovery

After a virtual machine reboots, `claude-recover` re-establishes mounts, frees disk space if necessary and reopens interrupted Claude sessions with `--resume`.

## How it works

Recovery rests on one fact: a reboot destroys the very state needed to restore from. So the state is saved **before** the reboot, continuously.

- **Snapshot.** A `systemd --user` timer runs `claude-recover snapshot` every minute. The snapshot records the nearest interactive Claude in each pane, in tmux display order. It follows shell and launcher parents, checks the process start time when available and excludes nested SDK sessions. A live registry entry with a matching start time and pane label but no verifiable parent chain prevents a partial snapshot from replacing the last good one.
- **Restore.** `claude-recover` (the default action is `restore`) picks the newest snapshot that belongs to a **different** boot, then runs five phases: `disk-pre`, `mounts`, `compose`, `disk-post`, `sessions`. A session is reopened only if it is not already running and its transcript still exists.
- **Window names.** Recovery pins meaningful names from the snapshot. With [task titles](../../scripts/agentctl/README.md#pane-title) enabled, a placeholder such as `Task` or `Задача` leaves automatic renaming on for that window. The local tmux format can then follow the title Claude restores.
- **Boot trigger.** `claude-recover.service` runs `restore --auto` once per boot, after `ccgram.service` by default. `--auto` opens sessions and then waits for the user's command; it never answers a pending question.
- **No double restore.** A `done-<boot_id>` marker stops a second automatic run in the same boot. A restore that skipped sessions (no tmux session, deadline reached) writes no marker.
- **Second reboot during a restore.** While a restore is pending, the snapshot timer does not write snapshots of the new boot. Otherwise a partial snapshot would hide the full one.

## Commands

```bash
claude-recover                      # restore after a reboot
claude-recover --dry-run            # print the plan, change nothing
claude-recover status               # snapshot age, snapshot vs live sessions
claude-recover status --check-fresh 180   # exit 0 when the snapshot is fresh and matches live sessions
claude-recover restore --dry-run --any-boot --format json   # idempotency check on a live system
claude-recover restore --dry-run --simulate-reboot --format json   # inspect the proposed launch commands
claude-recover restore --mounts-only            # mount the registered mounts again; needs no snapshot
claude-recover restore --mounts-only --dry-run   # print the plan for the registered mounts, mount nothing
```

## Mounting the registered mounts again

Mounts can fall without a reboot, for example when the disk filled up completely. `claude-recover restore --mounts-only` mounts them again and needs no snapshot: it reads the mounts registered in the arc registry, checks each mount directory and runs the mounts phase alone. A mount that is already mounted, one whose entry no longer answers, one whose store directory is gone and one held back for low disk space (under 10 GiB, unless it is essential) is named in the plan with its reason and is not mounted. The rest are mounted in registry order, essential mounts first when free space is low. After the mounts phase the command checks every planned mount again: one that is still not mounted is reported as `hook-failed` together with the output of the mounts hook or the reason the check found, and the command exits 1. `--dry-run` prints the plan and mounts nothing.

The command reads no snapshot, plans no cleanup and opens no session. A registry file that cannot be read, a missing one included, is an error: the command names the file and exits 1. An empty registry mounts nothing, says so and exits 0. The command refuses to run together with `--snapshot`, `--mode`, `--simulate-reboot`, `--any-boot` and `--auto`.

## Restoring a launcher profile

Register each trusted launcher locally with an executable or a symlink under
`~/.config/claude/recover.d/launchers/` (or `$CLAUDE_RECOVER_HOOKS_DIR/launchers/`).
For example, to register an installed wrapper named `claude-work`, run

```bash
mkdir -p -m 700 ~/.config/claude/recover.d/launchers
ln -s ~/.local/bin/claude-work ~/.config/claude/recover.d/launchers/claude-work
```

For a shell function, place an executable script of the same name there that sources
the launcher definitions and forwards `"$@"` to the function. Named functions from
`claude-launchers.sh` set `CLAUDE_RECOVER_LAUNCHER` for their invocation. Source the
updated definitions in existing shells before launching new sessions. A registered
outer wrapper takes precedence over any profile it calls internally.

The snapshot stores the registered name and explicit `--model` and `--effort` choices.
The wrapper supplies its own defaults and recreates temporary settings and credentials.
Recovery builds the command from the local registration and the session id. It never
replays a shell program or the full argument list. Older snapshots and unregistered
launches retain the usual `claude --resume` command.

If a recorded launcher is missing, non-executable or has invalid options, the plan
reports `skip-launcher` for that session. Other sessions can reopen. The failed run
leaves the boot eligible for retry. `status --check-fresh` also verifies that the
recorded launcher and options match the live session.

## Install

```bash
scripts/install-claude-recover-systemd.sh --dry-run   # see what would be written
scripts/install-claude-recover-systemd.sh             # units, ~/.local/bin/claude-recover
scripts/install-claude-recover-systemd.sh --uninstall
```

The installer enables the snapshot timer and **enables but does not start** the restore unit, so installing never runs a restore on a live system. User units start at boot only with linger on (`loginctl enable-linger $USER`).

## Disk space

The `disk-pre` and `disk-post` phases measure free space. Below the warn level (free under 15% or under 50 GiB) Core offers only safe cleanup: dangling Docker images and the builder cache. Below the hard minimum (10 GiB) restore mounts only the essential mounts and skips the rest. Cleanup that depends on an organization's tooling comes from hooks.

## Hooks

Executable files in `~/.config/claude/recover.d/<NN>-*.sh` run in every phase with `RECOVER_PHASE`, `RECOVER_PLAN`, `RECOVER_DISK_LEVEL` and `RECOVER_LOG` set. Exit code 10 means "nothing to do". A hook must honour `RECOVER_DRY_RUN=1`. Hook output goes to `hooks.log` in the state directory.

## Behaviour worth knowing

- **When tmux fails (`TmuxError`), snapshot exits 1.** The snapshot unit then shows as failed, no empty snapshot is written and the `last-ok` stamp is not refreshed, so `status --check-fresh` starts failing. This is deliberate: an empty snapshot would look newer than the real pre-crash one.
- **The liveness check walks `/proc` for every session it opens and for every redecide.** `alive_session_ids` scans every `/proc/<pid>` whenever tmux has panes, once per session restore opens and once per redecide, not once per run. On a machine with thousands of processes and dozens of sessions the cost is noticeable.

## What recovery never does

- starts or restarts the tmux server, or touches `ccgram`;
- answers a question a session was waiting on, or sends a prompt;
- stores secrets: only whitelisted environment variables enter a snapshot;
- runs a destructive cleanup without a confirmation step.

## Tests

`scripts/tests/test_claude_recover.py` and `test_claude_recover_mounts_only.py`, plus `claude_recover_mutants.py` (each invariant has a mutant that the tests must kill), `test_install_claude_recover_systemd.py` and `test_claude_launchers_recover.py`.
