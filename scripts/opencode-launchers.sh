#!/usr/bin/env bash
# opencode-launchers.sh — launch an OpenCode session bound to the agent's integration directory.
#
# Source this file from ~/.bashrc or ~/.zshrc. It defines:
#   opencode_launch [args...]                       start the pinned OpenCode in the integration's environment
#   opencode_launch --serve [--connection-file P]   start `opencode serve` there, headless, on a free loopback
#                                                   port with a password; the connection ({host, port, password},
#                                                   mode 0600) is written to P, else to state/connection.<pid>.json
#                                                   under the integration directory (the path is printed to
#                                                   standard error), and removed on exit, also on SIGHUP/SIGQUIT
#   opencode_env_export                             print the launch environment as shell lines (`eval` them)
#
# Bare `opencode` is untouched: it loads nothing of the integration. The launch drops the caller's
# CLAUDE_CODE_SESSION_ID so the session binds the OpenCode host, never Claude. Setup, settings and the
# credential convention: integrations/opencode/README.md. Install first: scripts/install-opencode-host.sh install.
#
# Env seams: AGENT_OPENCODE_BIN (the binary, default the probe's pinned location), AGENT_OPENCODE_HOME (the
# integration directory), CLAUDE_AGENT_HOME (the agent home, which holds opencode.local.toml).
#
# Works in bash and zsh: self-locates via BASH_SOURCE (bash) or $0 (zsh).

_OPENCODE_LAUNCHERS_SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"

_opencode_launch_py() {
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$_OPENCODE_LAUNCHERS_SCRIPTS_DIR${PYTHONPATH:+:$PYTHONPATH}" \
    python3 -m lib.opencode_launch "$@"
}

opencode_launch() {
  _opencode_launch_py launch "$@"
}

opencode_env_export() {
  _opencode_launch_py export
}
