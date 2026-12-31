#!/usr/bin/env bash
# Run a command under a per-user task cap (RLIMIT_NPROC) and a wall-clock timeout.
#
#   cap-run.sh [--extra-tasks N] [--timeout S] [--own-tasks N [guard...]] -- <command...>
#
# For the first trial of anything that spawns processes per invocation (test
# parallelizers, pools, recursive hooks): a wrong guard then ends as a failed fork
# (EAGAIN) in the trial, not as an exponential process tree on the host. The cap is
# the user's task count now plus N, and is never above a limit already in force, so
# a nested call clamps instead of raising. Not enforced for root.
# --own-tasks N bounds the run's own process tree instead: the supervisor re-sets the
# tree's soft RLIMIT_NPROC to (other tasks) + N + 128 every 0.5 s, so other sessions'
# later growth cannot consume the run's headroom, and kills the tree past N + 128.
# A daemonized child that re-parents to init leaves the tree and so escapes this mode's
# bound (the count-based cap bounded such daemons machine-wide) — accepted: the budget
# is for the run's own tree. Away from Linux, or without resource.prlimit, the
# count-based cap stays.
# --cpu-cores C, --min-free-memory-gb G, --min-free-disk-gb G, --max-read-gb G,
# --max-written-gb G and --guard-dir D are guards of that supervisor's run: the tree is
# ended when it uses more processors on average than C, has had more read or written
# than G, or the machine has been short of memory or of disk for 3 seconds. They
# need --own-tasks and are refused without it; where that supervisor cannot run, a run
# that asked for them is refused before it starts.
# See memory-global/leaves/fanout-trial-under-cap.md.
set -u

extra=512 # config.md: fanout-cap-extra-tasks
secs=3600 # config.md: fanout-cap-timeout-s
own=""
guards=() # the supervisor's guards as asked, each with its value
guard_count=0

usage() {
    echo "usage: cap-run.sh [--extra-tasks N] [--timeout S] [--own-tasks N [guard...]] -- <command...>" >&2
    exit 2
}

is_uint() {
    case "$1" in
        '' | *[!0-9]*) return 1 ;;
    esac
    return 0
}

while [ $# -gt 0 ]; do
    case "$1" in
        --extra-tasks) [ $# -ge 2 ] || usage; extra=$2; shift 2 ;;
        --timeout) [ $# -ge 2 ] || usage; secs=$2; shift 2 ;;
        --own-tasks) [ $# -ge 2 ] || usage; own=$2; shift 2 ;;
        --cpu-cores | --min-free-memory-gb | --min-free-disk-gb | --max-read-gb | --max-written-gb | --guard-dir)
            [ $# -ge 2 ] || usage; guards+=("$1" "$2"); guard_count=$((guard_count + 2)); shift 2 ;;
        --) shift; break ;;
        *) usage ;;
    esac
done
[ $# -gt 0 ] || usage
is_uint "$extra" || usage
is_uint "$secs" || usage
[ -z "$own" ] || { is_uint "$own" || usage; [ "$own" -gt 0 ] || usage; }
# A guard is read by the --own-tasks supervisor alone; without it there is nothing to keep one.
[ "$guard_count" -eq 0 ] || [ -n "$own" ] || usage

# --own-tasks bounds the started tree itself, so the count-based cap below is not set:
# a per-tree soft limit raised as others grow is the cap (a nested call clamps through
# the supervisor's own inherited soft limit). The supervisor touches only PIDs in the
# tree it started and never raises a hard limit.
if [ -n "$own" ]; then
    if [ "$(uname -s)" != "Linux" ]; then
        why="--own-tasks unsupported away from Linux"
    elif ! command -v python3 >/dev/null 2>&1; then
        why="--own-tasks needs python3"
    elif ! python3 -c 'import resource; raise SystemExit(0 if hasattr(resource, "prlimit") else 1)' 2>/dev/null; then
        why="--own-tasks needs resource.prlimit"
    else
        # An empty array expands to nothing here and to its words when it has some.
        exec python3 "$(dirname -- "$0")/lib/cap_own_tasks.py" \
            --own-tasks "$own" --timeout "$secs" ${guards[@]+"${guards[@]}"} -- "$@"
    fi
    # Only that supervisor reads the guards: a run that asked for them is refused before
    # it starts rather than started without them.
    if [ "$guard_count" -gt 0 ]; then
        echo "cap-run.sh: $why; the guards asked for need that supervisor, so nothing is started" >&2
        exit 2
    fi
    echo "cap-run.sh: $why; keeping the count-based cap" >&2
fi

uid=$(id -u)
if [ "$(uname -s)" = "Linux" ]; then
    # RLIMIT_NPROC counts threads on Linux, so count threads, not processes.
    count=$(ps -u "$uid" -o nlwp= | awk '{s += $1} END {print s + 0}')
else
    count=$(ps -u "$uid" -o pid= | awk 'END {print NR}')
fi

want=$((count + extra))
cap=$want
for lim in "$(ulimit -Su)" "$(ulimit -Hu)"; do
    if is_uint "$lim" && [ "$lim" -lt "$cap" ]; then
        cap=$lim
    fi
done
if [ "$cap" -lt "$want" ]; then
    echo "cap-run.sh: requested cap $want clamped to $cap by a limit already in force" >&2
fi
ulimit -u "$cap" || { echo "cap-run.sh: cannot set ulimit -u $cap" >&2; exit 2; }
# The command can tell it runs capped: it compares this value with its own RLIMIT_NPROC.
export CAP_RUN_NPROC="$cap"

# --foreground keeps timeout in the caller's process group, so a group kill from a
# supervising runner reaches the whole tree instead of orphaning it.
if command -v timeout >/dev/null 2>&1; then
    exec timeout --foreground -k 10 "$secs" "$@"
fi
echo "cap-run.sh: 'timeout' not found; running without a time limit" >&2
exec "$@"
