"""The isolation rules of the live commands: a sandbox around the whole command, and inside it one
fresh root R for every OpenCode run's environment.

``enter_box`` restarts a ``run`` or ``negative`` command inside ``bwrap``, where the system is
read-only, the user's directories are empty, only the state subdirectories of
``WRITABLE_STATE_DIRS`` reach outside, there is no network and the environment is built from
scratch. ``docs/operations/opencode-probe.md`` states what that does and does not prove.

R is created directly under ``<state>/runs/`` with a ``probe-run`` marker; a runs/ entry
without ``record.json`` is no record, so ``check-record`` never reads R. HOME, the agent
home (``CLAUDE_AGENT_HOME`` / ``CLAUDE_CONFIG_DIR``, which ``config_root.agent_home()``
reads before HOME), every XDG directory and the OpenCode config locations point into R.
Before a case runs, a child process with that environment asserts that the agent home
and each path the run uses lie under R; otherwise the case is ``unobserved``. The runner
removes the roots of a passing case; the roots of any other case stay as evidence (without
the binary copy, which every world drops on exit).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import core

MARKER = "probe-run"
AGENT_HOME_FILES = ("CLAUDE.md", "config.md", "memory-global/MEMORY.md")
AGENT_HOME_DIRS = ("skills", "agents")
PATH_KEYS = ("HOME", "CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
             "XDG_STATE_HOME", "XDG_CACHE_HOME", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR")
CREATED_ROOTS: list[Path] = []
KEPT_FROM_CALLER = ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR", "AGENT_OPENCODE_PROBE_STATE")


BOXED_COMMANDS = ("run", "negative")
# Only the box can put a file directly in the root-owned /run, so it says "already inside".
BOX_MARKER = Path("/run/opencode-probe-box")
BOX_BIN = "/run/opencode-probe/bin"
BOX_HOME = "/run/opencode-probe/home"
HIDDEN_DIRS = ("/home", "/tmp", "/run", "/var/tmp")
WRITABLE_STATE_DIRS = ("runs", "negative", "e2e")
LOCALE_KEYS = ("LANG", "LC_ALL", "TERM")


class BoxUnavailable(Exception):
    """The sandbox cannot be built or started; nothing runs outside it instead."""


class ScratchNotInEffect(Exception):
    """The isolated environment did not take effect; the case is ``unobserved``."""


def box_executables() -> dict[str, str]:
    """The real files of ``bwrap``, ``rg`` and ``opencode`` (``AGENT_OPENCODE_BIN`` or PATH)."""
    spelled = {"bwrap": "bwrap", "rg": "rg", "opencode": os.environ.get("AGENT_OPENCODE_BIN") or "opencode"}
    found = {}
    for name, command in spelled.items():
        path = shutil.which(command)
        if path is None:
            raise BoxUnavailable(f"opencode live: binary {command} ({name}) is not an executable file")
        found[name] = os.path.realpath(path)
    return found


def _checkouts() -> list[str]:
    """The checkout running the command and the one holding its Git common directory."""
    repo = str(core.REPO_ROOT)
    done = subprocess.run(["git", "-C", repo, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                          capture_output=True, text=True)
    if done.returncode != 0:
        return [repo]
    common = Path(done.stdout.strip())
    return [repo, str(common.parent if common.name == ".git" else common)]


def box_command(command: list[str]) -> tuple[list[str], dict[str, str]]:
    """The argv and environment that run ``command`` inside the box, under ``scripts/cap-run.sh``."""
    tools = box_executables()
    state = core.state_dir().resolve()
    writable = [state / name for name in WRITABLE_STATE_DIRS]
    for path in writable:
        path.mkdir(parents=True, exist_ok=True)
    argv = [str(core.REPO_ROOT / "scripts" / "cap-run.sh"), "--", tools["bwrap"],
            "--die-with-parent", "--unshare-net", "--unshare-pid", "--unshare-ipc",
            "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
    # bwrap applies mounts in order: the empty directories must precede what is mounted back into them.
    for hidden in HIDDEN_DIRS:
        argv += ["--tmpfs", os.path.realpath(hidden)]
    for path in [*_checkouts(), sys.prefix, sys.base_prefix]:
        argv += ["--ro-bind", path, path]
    for name in ("opencode", "rg"):
        argv += ["--ro-bind", tools[name], f"{BOX_BIN}/{name}"]
    for path in writable:
        argv += ["--bind", str(path), str(path)]
    argv += ["--ro-bind", "/dev/null", str(BOX_MARKER), "--dir", BOX_HOME,
             "--chdir", str(core.REPO_ROOT), "--", *command]
    env = {key: os.environ[key] for key in LOCALE_KEYS if key in os.environ}
    env.update({"PATH": os.pathsep.join([BOX_BIN, f"{sys.prefix}/bin", "/usr/local/bin", "/usr/bin", "/bin"]),
                "HOME": BOX_HOME, "TMPDIR": "/tmp", "PYTHONDONTWRITEBYTECODE": "1",
                "AGENT_OPENCODE_BIN": f"{BOX_BIN}/opencode", "AGENT_OPENCODE_PROBE_STATE": str(state)})
    return argv, env


def enter_box(argv: list[str]) -> int | None:
    """Replace this process (``argv`` is its ``sys.argv``) with the same command inside the box when
    it names a boxed command and is outside. Returns None when there is nothing to box, and the exit
    code 2, with the reason on stderr, when the box cannot start."""
    if len(argv) < 2 or argv[1] not in BOXED_COMMANDS or BOX_MARKER.exists():
        return None
    command = [sys.executable, os.path.realpath(argv[0]), *argv[1:]]
    try:
        boxed, env = box_command(command)
        trial = subprocess.run([*boxed[:-len(command)], "/bin/true"], env=env, capture_output=True, text=True)
        if trial.returncode != 0:
            raise BoxUnavailable(f"the sandbox does not start (exit {trial.returncode}): "
                                 f"{trial.stderr.strip()[-300:]}")
        os.execve(boxed[0], boxed, env)
    except (BoxUnavailable, OSError) as exc:
        print(f"opencode box: {exc}", file=sys.stderr)
        return 2


def make_root(state: Path | None = None) -> Path:
    """A fresh run root directly under ``<state>/runs`` (``mktemp -d -p``) with its marker."""
    runs = (state or core.state_dir()) / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="root.", dir=runs)).resolve()
    (root / MARKER).write_text("opencode probe run root\n", encoding="utf-8")
    CREATED_ROOTS.append(root)
    return root


def fill_agent_home(root: Path, repo_root: Path | None = None) -> Path:
    """Byte copies of the agent-home sources of the repo the suite runs from, under
    R/home/.claude-agent, so ``skills_dir()`` and the view generator find them under R."""
    repo_root = repo_root or core.REPO_ROOT
    agent_home = root / "home" / ".claude-agent"
    agent_home.mkdir(parents=True, exist_ok=True)
    for rel in AGENT_HOME_FILES:
        source = repo_root / rel
        if source.is_file():
            (agent_home / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, agent_home / rel)
    for rel in AGENT_HOME_DIRS:
        source = repo_root / rel
        if source.is_dir():
            shutil.copytree(source, agent_home / rel, symlinks=False, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", ".git"))
    return agent_home


def isolated_env(root: Path, caller: dict | None = None) -> dict[str, str]:
    """The environment of every OpenCode run of the suite (see the module docstring)."""
    root = Path(root).resolve()
    caller = dict(os.environ if caller is None else caller)
    env = {key: caller[key] for key in KEPT_FROM_CALLER if key in caller}
    home = root / "home"
    agent_home = home / ".claude-agent"
    for path in (home, agent_home, root / "xdg" / "config", root / "xdg" / "data",
                 root / "xdg" / "state", root / "xdg" / "cache", root / "opencode-config"):
        path.mkdir(parents=True, exist_ok=True)
    fill_agent_home(root)
    env.update({
        "HOME": str(home),
        "CLAUDE_AGENT_HOME": str(agent_home),
        "CLAUDE_CONFIG_DIR": str(agent_home),
        "XDG_CONFIG_HOME": str(root / "xdg" / "config"),
        "XDG_DATA_HOME": str(root / "xdg" / "data"),
        "XDG_STATE_HOME": str(root / "xdg" / "state"),
        "XDG_CACHE_HOME": str(root / "xdg" / "cache"),
        "OPENCODE_CONFIG": str(root / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(root / "opencode-config"),
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
    })
    return env


def place_binary(root: Path, source: str | None = None) -> str:
    """A copy of the binary under test at ``R/bin/opencode``. OpenCode lists the directory above
    the binary's own ``bin`` as a config directory, so running the installed
    ``~/.opencode/bin/opencode`` would load the user's ``~/.opencode`` into an isolated run; a
    copy, not a link, so nothing written through R can reach the installed file."""
    source = source or core.opencode_bin()
    target = root / "bin" / "opencode"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copy2(source, target)
    return str(target)


def drop_binary(root: Path) -> None:
    shutil.rmtree(root / "bin", ignore_errors=True)


def remove_root(root: Path) -> None:
    """Delete a run root made by ``make_root``; anything else is left alone."""
    root = Path(root)
    if root.parent.name == "runs" and root.name.startswith("root.") and (root / MARKER).is_file():
        shutil.rmtree(root)


HOME_STAND_INS = {
    ".claude/CLAUDE.md": "stand-in global instructions\n",
    ".claude/skills/stand-in/SKILL.md": "---\nname: stand-in\ndescription: stand-in\n---\nstand-in\n",
    ".agents/skills/stand-in-agents/SKILL.md":
        "---\nname: stand-in-agents\ndescription: stand-in\n---\nstand-in\n",
    ".config/opencode/opencode.json": "{}\n",
    ".opencode/stand-in.txt": "stand-in\n",
}


def seed_home_stand_ins(root: Path) -> dict[str, str]:
    """Stand-ins of the HOME-level OpenCode and Claude locations; {relative path: sha256}
    so a case can show a write through HOME left them byte-identical."""
    home = root / "home"
    for rel, text in HOME_STAND_INS.items():
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return home_stand_in_digests(root)


def home_stand_in_digests(root: Path) -> dict[str, str]:
    home = root / "home"
    return {rel: hashlib.sha256((home / rel).read_bytes()).hexdigest() if (home / rel).is_file()
            else "missing" for rel in HOME_STAND_INS}


_ASSERT_SNIPPET = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
from lib import config_root
print(json.dumps({"agent_home": os.path.realpath(str(config_root.agent_home())),
                  "paths": {k: os.path.realpath(os.environ.get(k, "")) for k in sys.argv[2:]}}))
"""


def assert_scratch_in_effect(root: Path, env: dict[str, str]) -> None:
    """Raise ScratchNotInEffect unless, in a child process with ``env``, the agent home and
    every path of PATH_KEYS lie under R."""
    root_real = os.path.realpath(root)
    scripts_dir = str(core.REPO_ROOT / "scripts")
    result = subprocess.run([sys.executable, "-c", _ASSERT_SNIPPET, scripts_dir, *PATH_KEYS],
                            env=env, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise ScratchNotInEffect(f"assertion child failed: {result.stderr[-300:]}")
    seen = json.loads(result.stdout)
    outside = {k: v for k, v in {"agent_home": seen["agent_home"], **seen["paths"]}.items()
               if not (v == root_real or v.startswith(root_real + os.sep))}
    if outside:
        raise ScratchNotInEffect(f"paths outside the run root: {sorted(outside.items())}")
