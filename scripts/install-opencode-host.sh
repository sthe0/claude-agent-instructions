#!/usr/bin/env bash
# install-opencode-host.sh — install or remove the OpenCode host's integration directory.
#
#   install-opencode-host.sh [install] [--integration-dir DIR] [--layer-root DIR]...
#   install-opencode-host.sh remove  [--integration-dir DIR]
#
# `install` is the default when the first argument is an option; a call with no argument prints the usage.
#
# The integration directory is DIR, else $AGENT_OPENCODE_HOME, else `opencode` under the agent home. Install
# writes only there: the gate shim (a copy of integrations/opencode/plugin/) and the generated instruction view
# (scripts/opencode-view.py); the XDG roots, the generated config file and the shadow transcripts are created by
# the launch command on use. It never touches the user's own OpenCode config, the Claude settings or any
# repository. Remove deletes only that directory, and only one this script installed (it carries the marker file).
#
# A session that was not started by `opencode_launch` (scripts/opencode-launchers.sh) loads nothing from here.
set -euo pipefail

SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
PLUGIN_DIR="$SCRIPTS_DIR/../integrations/opencode/plugin"
MARKER=".agent-opencode-integration"
export PYTHONDONTWRITEBYTECODE=1

usage() {
  echo "usage: install-opencode-host.sh [install]|remove [--integration-dir DIR] [--layer-root DIR]..." >&2
  echo "  a leading option (the first argument starts with --) means install" >&2
  exit 2
}

[[ $# -ge 1 ]] || usage
if [[ "$1" == --* ]]; then
  command=install
else
  command="$1"
  shift
fi
dest=""
layer_roots=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --integration-dir) [[ $# -ge 2 ]] || usage; dest="$2"; shift 2 ;;
    --layer-root) [[ $# -ge 2 ]] || usage; layer_roots+=(--layer-root "$2"); shift 2 ;;
    *) usage ;;
  esac
done
if [[ -z "$dest" ]]; then
  dest="$(PYTHONPATH="$SCRIPTS_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 -m lib.opencode_launch integration-dir)"
fi
[[ -n "$dest" && "$dest" == /* ]] || { echo "install-opencode-host: the integration directory must be an absolute path" >&2; exit 2; }

[[ ! -L "$(realpath -ms -- "$dest")" ]] || { echo "install-opencode-host: $dest is a symbolic link; refusing" >&2; exit 2; }
dest="$(realpath -m -- "$dest")"
agent_home="$(PYTHONPATH="$SCRIPTS_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 -m lib.opencode_launch agent-home)"
repo_root="$(realpath -- "$SCRIPTS_DIR/..")"
for protected in / "$HOME" "$agent_home" "$repo_root"; do
  protected="$(realpath -m -- "$protected")"
  if [[ "$dest" == "$protected" || "$protected" == "$dest"/* ]]; then
    echo "install-opencode-host: $dest is, or contains, $protected; refusing" >&2
    exit 2
  fi
done

case "$command" in
  install)
    if [[ -d "$dest" && ! -f "$dest/$MARKER" && -n "$(ls -A -- "$dest")" ]]; then
      echo "install-opencode-host: $dest exists, is not empty and was not installed by this script; refusing" >&2
      exit 2
    fi
    mkdir -p "$dest/agent-gates" "$dest/state" "$dest/data"
    echo "agent opencode integration; remove with install-opencode-host.sh remove" > "$dest/$MARKER"
    cp "$PLUGIN_DIR/agent-gates.ts" "$PLUGIN_DIR/package.json" "$dest/agent-gates/"
    python3 "$SCRIPTS_DIR/opencode-view.py" build --integration-dir "$dest" ${layer_roots[@]+"${layer_roots[@]}"}
    echo "install-opencode-host: installed into $dest"
    ;;
  remove)
    if [[ ! -d "$dest" ]]; then
      echo "install-opencode-host: nothing to remove at $dest"
      exit 0
    fi
    [[ -f "$dest/$MARKER" ]] || { echo "install-opencode-host: $dest was not installed by this script (no $MARKER); not removing" >&2; exit 1; }
    rm -rf "$dest"
    echo "install-opencode-host: removed $dest"
    ;;
  *) usage ;;
esac
