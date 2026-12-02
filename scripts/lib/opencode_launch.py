"""The launch of an OpenCode session bound to the agent's integration directory.

`scripts/opencode-launchers.sh` calls this module: `export` prints the launch environment as shell lines,
`launch` starts the pinned binary in it, with `--serve` as an `opencode serve` the caller drives headless.

The environment keeps the user's own OpenCode config out of the session (XDG roots, the generated config
file and the view directory all lie in the integration directory), switches project config off (the gate
shim refuses a session without it), marks the host (`AGENTCTL_RUNTIME_HOST`, never read from a model id) and
points the shim at the bridge. The host's session ids the caller inherited are dropped: a Claude session id
would win in `runtime_host.detect_host`. The credential is never in the environment this module builds: the
generated config names it as `{env:NAME}` or `{file:PATH}`.

`--serve` binds 127.0.0.1 on a free port passed explicitly and puts a password on the server, because the
server's shell route runs a command with none of the gates. The connection (`host`, `port`, `password`) goes
to a mode-0600 file that is removed when the launcher exits; the server's own output passes through a filter
that replaces the password, so it reaches no log.
"""
from __future__ import annotations

import json
import os
import secrets
import shlex
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Mapping, Sequence

from . import host_stamp, opencode_env, opencode_spawn
from . import opencode_events as oe
from .config_root import agent_home
from .runtime_models import HOST_OPENCODE

TEMPLATE = oe.REPOSITORY_ROOT / "integrations" / "opencode" / "config.template.json"
BRIDGE = oe.REPOSITORY_ROOT / "scripts" / "opencode-gate-bridge.py"
VIEW_ENTRY = "AGENTS.md"
SERVER_PASSWORD_ENV = "OPENCODE_SERVER_PASSWORD"
DROPPED = ("CLAUDE_CODE_SESSION_ID", oe.HARNESS_SESSION_ENV)
LOOPBACK = "127.0.0.1"
PASSWORD_LINE = "server password "
LISTENING_LINE = "server listening"
PASSWORD_WAIT_S = 3.0
REDACTED = "<redacted>"
CONNECTION_FILE = "connection.json"


class LaunchRefused(Exception):
    pass


def view_dir(integration: Path) -> Path:
    return Path(integration) / "config-dir"


def launch_config_file(integration: Path) -> Path:
    return Path(integration) / "spawns" / "launch" / "config.json"


def xdg_roots(integration: Path) -> dict[str, str]:
    base = Path(integration)
    return {"XDG_CONFIG_HOME": str(base / "config"), "XDG_DATA_HOME": str(base / "data"),
            "XDG_STATE_HOME": str(base / "xdg-state"), "XDG_CACHE_HOME": str(base / "cache")}


def _substituted(value, integration: Path):
    if isinstance(value, str):
        return value.replace("{integration}", str(integration))
    if isinstance(value, list):
        return [_substituted(item, integration) for item in value]
    if isinstance(value, dict):
        return {key: _substituted(item, integration) for key, item in value.items()}
    return value


def config_body(integration: Path) -> dict:
    """The generated config file: the template with the integration path filled in, and the provider block."""
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    return {**_substituted(template, integration), **(opencode_env.provider_config() or {})}


def write_launch_config(integration: Path) -> Path:
    """Write the config file mode 0600: the provider block may be the user's own."""
    path = launch_config_file(integration)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = json.dumps(config_body(integration), indent=2, sort_keys=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)
    return path


def env_delta(integration: Path, version: str) -> dict[str, str]:
    """What the launch adds to the caller's environment."""
    base = Path(integration)
    state = base / "state"
    delta = dict(xdg_roots(integration))
    delta.update(oe.PROJECT_CONFIG_OFF)
    delta.update({
        "OPENCODE_CONFIG": str(launch_config_file(integration)),
        oe.OPENCODE_CONFIG_DIR_ENV: str(view_dir(integration)),
        "OPENCODE_CONFIG_CONTENT": opencode_env.config_content(),
        opencode_env.DISABLE_AUTOUPDATE: "1",
        oe.RUNTIME_HOST_ENV: HOST_OPENCODE,
        host_stamp.HARNESS_VERSION_ENV: version,
        oe.INTEGRATION_ENV: str(base),
        oe.GATE_BRIDGE_ENV: str(BRIDGE),
        oe.GATE_PYTHON_ENV: sys.executable,
        "AGENT_GATE_LOG": str(state / "gates.log"),
        "AGENT_GATE_SETUP_MARKER": str(state / "setup.marker"),
    })
    return delta


def launch_env(base: Mapping[str, str], delta: Mapping[str, str]) -> dict[str, str]:
    env = {key: value for key, value in base.items() if key not in DROPPED}
    env.update(delta)
    return env


def export_text(delta: Mapping[str, str]) -> str:
    lines = [f"unset {name}" for name in DROPPED]
    lines += [f"export {name}={shlex.quote(value)}" for name, value in sorted(delta.items())]
    return "\n".join(lines) + "\n"


def credential_problem(environ: Mapping[str, str]) -> str | None:
    table = opencode_env.settings()
    problem = opencode_spawn.credential_problem(table, environ)
    if problem:
        return problem
    named = table.get("opencode-credential-file")
    if not named:
        return None
    path = Path(str(named)).expanduser()
    if path.stat().st_mode & 0o077:
        return f"the credential file named in {opencode_env.SETTINGS_FILE} must be mode 0600, it is not"
    denied = oe.credential_paths(oe.integration_dir(), agent_home(), oe.configured_credential_file(agent_home()))
    if path.resolve() not in denied:
        return "the credential file is not one the gates deny: name it in opencode.local.toml"
    return None


def binary_path() -> str:
    from opencode_probe import core

    return core.opencode_bin()


def preflight(binary: str, environ: Mapping[str, str]) -> tuple[str | None, str]:
    """(problem, version): the first precondition the launch lacks, else None; the version of the binary is
    read once here."""
    from opencode_probe import core

    if not (os.path.isfile(binary) and os.access(binary, os.X_OK)):
        return f"the binary {binary} is not an executable file", ""
    try:
        pinned = str(core.read_pin()["version"])
    except (core.InternalError, KeyError) as exc:
        return f"the pinned OpenCode version cannot be read: {exc}", ""
    seen = opencode_spawn.binary_version(binary)
    if seen != pinned:
        return f"{binary} reports {seen!r}, the pin is {pinned!r}", seen
    integration = oe.integration_dir()
    for needed in (opencode_spawn.shim_file(integration), view_dir(integration) / VIEW_ENTRY):
        if not needed.is_file():
            return f"the integration is not installed: {needed} is missing", seen
    if not opencode_spawn.in_harness_root():
        problem = opencode_spawn.probe_record_problem(core.state_dir(), pinned, "adapter")
        if problem:
            return problem, seen
    if opencode_env.provider_config() is None:
        return (f"no `opencode-provider` in {opencode_env.SETTINGS_FILE} under {agent_home()} and no provider "
                "in the user's OpenCode config"), seen
    return credential_problem(environ), seen


def prepared(environ: Mapping[str, str]) -> tuple[str, dict[str, str], dict[str, str]]:
    """(binary, delta, env) of a launch; raises LaunchRefused when a precondition is missing. Writes the
    generated config file."""
    binary = binary_path()
    problem, version = preflight(binary, environ)
    if problem:
        raise LaunchRefused(problem)
    integration = oe.integration_dir()
    write_launch_config(integration)
    (integration / "state").mkdir(parents=True, exist_ok=True)
    for path in xdg_roots(integration).values():
        Path(path).mkdir(parents=True, exist_ok=True)
    delta = env_delta(integration, version)
    return binary, delta, launch_env(environ, delta)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((LOOPBACK, 0))
        return sock.getsockname()[1]


def write_connection(path: Path, port: int, password: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump({"host": LOOPBACK, "port": port, "password": password}, handle)
    os.replace(scratch, path)


class ConnectionWriter:
    """Writes the connection file once, with the password the server prints, or with the one the launcher
    set when the server is listening and has printed none within PASSWORD_WAIT_S."""

    def __init__(self, path: Path, port: int, password: str):
        self.path, self.port, self.password = path, port, password
        self.written = False
        self.lock = threading.Lock()

    def write(self, password: str | None = None) -> None:
        with self.lock:
            if self.written:
                return
            write_connection(self.path, self.port, password or self.password)
            self.written = True

    def listening(self) -> None:
        timer = threading.Timer(PASSWORD_WAIT_S, self.write)
        timer.daemon = True
        timer.start()


def filter_output(stream, sink, writer: ConnectionWriter, password: str) -> None:
    """Pass the server's output on with every password replaced; the password line fills the connection file."""
    printed = None
    for line in stream:
        if line.startswith(PASSWORD_LINE):
            printed = line[len(PASSWORD_LINE):].strip()
            writer.write(printed)
        elif LISTENING_LINE in line:
            writer.listening()
        for secret in (printed, password):
            if secret:
                line = line.replace(secret, REDACTED)
        sink.write(line)
        sink.flush()


def serve(binary: str, env: dict[str, str], connection: Path, extra: Sequence[str]) -> int:
    port = free_port()
    password = secrets.token_urlsafe(24)
    env = {**env, SERVER_PASSWORD_ENV: password}
    argv = [binary, "serve", "--hostname", LOOPBACK, "--port", str(port), *extra]
    writer = ConnectionWriter(connection, port, password)
    proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            start_new_session=True)

    def stop(_signal, _frame):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        filter_output(proc.stdout, sys.stdout, writer, password)
        return proc.wait()
    finally:
        with writer.lock:
            writer.written = True
        try:
            connection.unlink()
        except FileNotFoundError:
            pass


def parse_launch_args(argv: Sequence[str]) -> tuple[bool, Path | None, list[str]]:
    serve_mode, connection, rest = False, None, []
    items = list(argv)
    while items:
        item = items.pop(0)
        if item == "--serve":
            serve_mode = True
        elif item == "--connection-file":
            if not items:
                raise LaunchRefused("--connection-file needs a path")
            connection = Path(items.pop(0))
        elif item == "--":
            rest += items
            break
        else:
            rest.append(item)
    if connection is not None and not serve_mode:
        raise LaunchRefused("--connection-file applies to --serve only")
    return serve_mode, connection, rest


def main(argv: Sequence[str]) -> int:
    command, rest = (argv[0], list(argv[1:])) if argv else ("", [])
    try:
        if command == "integration-dir":
            sys.stdout.write(f"{oe.integration_dir()}\n")
            return 0
        if command == "export":
            _, delta, _ = prepared(os.environ)
            sys.stdout.write(export_text(delta))
            return 0
        if command == "launch":
            serve_mode, connection, args = parse_launch_args(rest)
            binary, delta, env = prepared(os.environ)
            if serve_mode:
                path = connection or (oe.integration_dir() / "state" / CONNECTION_FILE)
                return serve(binary, env, path, args)
            os.execve(binary, [binary, *args], env)
    except LaunchRefused as exc:
        sys.stderr.write(f"opencode-launch: refused: {exc}\n")
        return 2
    sys.stderr.write("usage: opencode_launch.py export | launch [--serve [--connection-file PATH]] [args...]\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
