"""G-target predicates: paths and programs a stage grant can never cover.

Difficulty removed: `agentctl/grants.py`'s validator needs one shared,
structural answer to "is this a widening of the agent's own permission
surface" so a grant that would let a spawned child rewrite its own
permissions, launch surface, or coordination-authority verbs can be refused
by SHAPE rather than by a list of literal strings scattered across the
validator, the guard hook, and a probe script. This module is that shape —
predicates only, no policy about what to DO with a match (that is the
validator's job).

Every predicate here fails toward TREATING SOMETHING AS A G-TARGET on
ambiguity — the caller (grants.validate_grants) refuses on True, so the
asymmetric cost of a false positive (a legitimate grant refused, surfaced to
the user as a plan-authoring error) is far cheaper than a false negative (a
widening grant silently accepted).
"""
from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath

from . import bash_write_targets, config_root, declared_home

# --- settings documents -----------------------------------------------------

_SETTINGS_BASENAME_RE = re.compile(r"^settings[^/]*\.json$", re.IGNORECASE)


def _norm(path: str) -> str:
    """Expanduser + `..`/`.`-collapsing + POSIX-slash normalization, without
    resolving symlinks or requiring existence — a grant-form path is a string
    in a TOML file, not yet a filesystem entry. `os.path.normpath` collapses
    a `..` segment textually (e.g. `~/.claude/../../etc` -> `/etc`) so an
    escaping relative component cannot dodge a protected-root containment
    check by riding along uncollapsed."""
    return str(PurePosixPath(os.path.normpath(str(Path(path).expanduser()))))


def is_live_settings(path: str) -> bool:
    """True iff `path` names a settings document the harness or the system
    actually loads from: `$CLAUDE_AGENT_HOME/settings*.json`,
    `~/.claude/settings*.json`, or `.../.claude/settings*.json` at any depth
    (a project-local settings file). Broader than `enumerate_live_settings`'s
    four concrete locations on purpose — this predicate exists to REFUSE a
    grant, so it must catch every settings document a plan could name, not
    only the ones this machine happens to have today."""
    if not isinstance(path, str) or not path.strip():
        return False
    norm = _norm(path)
    basename = norm.rsplit("/", 1)[-1]
    if not _SETTINGS_BASENAME_RE.match(basename):
        return False
    # Case-insensitive-filesystem variants (finding S2): the directory-component
    # and prefix comparisons below casefold both sides so a `.Claude`/`.CLAUDE`
    # spelling is caught the same as the lowercase form.
    parts_cf = [p.casefold() for p in norm.split("/")[:-1]]
    if ".claude" in parts_cf or ".claude-agent" in parts_cf:
        return True
    norm_cf = norm.casefold()
    agent_home_cf = _norm(str(config_root.agent_home())).casefold()
    if norm_cf.startswith(agent_home_cf + "/") or norm_cf == agent_home_cf:
        return True
    return False


def write_add_dir_surface_denied(base: str, candidate: str) -> bool:
    """True iff `candidate` (an already-resolved absolute path known to be
    under the already-resolved absolute `base`) falls inside one of the four
    guard DENY globs `spawn-specialist.py`'s `stage_grant_rules` pairs with
    every WRITE add_dir's `Edit(//base/**)` ALLOW: a `.claude` component at
    any depth, a `.git` component at any depth (covers both `.git/**` and
    bare `.git`), or a `settings*.json` basename. A write add_dir's raw
    filesystem grant would otherwise open this surface up underneath itself
    with no baseline deny to stop it (finding S4) — `grant_covers_call` must
    answer NOT-covered for exactly the paths the materialized deny rules
    would actually refuse, or a denial there is misreported as a
    materialization defect instead of the correctly-denied write it is."""
    try:
        rel_parts = PurePosixPath(candidate).relative_to(base).parts
    except ValueError:
        return False
    if not rel_parts:
        return False
    if ".claude" in rel_parts or ".git" in rel_parts:
        return True
    return bool(_SETTINGS_BASENAME_RE.match(rel_parts[-1]))


def enumerate_live_settings(child_cwd: str | None, root_cwd: str | None) -> list[str]:
    """The existing settings*.json documents among exactly the FOUR named
    locations a live harness could actually be loading from: the agent
    home's own settings, the personal `~/.claude` settings, and a
    project-local `.claude/settings*.json` under each of `child_cwd` and
    `root_cwd`. Deliberately does NOT walk the filesystem for other
    `.claude` directories (e.g. a sibling checkout) — this is a drift
    record of the locations THIS dispatch could plausibly affect, not a
    system-wide settings audit. Sorted, deduplicated by resolved path."""
    dirs: list[Path] = [config_root.agent_home(), config_root.harness_config_root()]
    for cwd in (child_cwd, root_cwd):
        if cwd:
            dirs.append(Path(cwd) / ".claude")
    seen: set[str] = set()
    out: list[str] = []
    for d in dirs:
        if not d.is_dir():
            continue
        for doc in sorted(d.glob("settings*.json")):
            try:
                key = str(doc.resolve())
            except OSError:  # pragma: no cover - unresolvable path
                key = str(doc)
            if key in seen:
                continue
            seen.add(key)
            out.append(key)
    return sorted(out)


# --- state dir / launch surfaces / protected roots --------------------------


def is_agentctl_state_path(path: str) -> bool:
    """True iff `path` is under agentctl's own state directory — a grant that
    could Edit/write there could forge a stage outcome or gate record."""
    if not isinstance(path, str) or not path.strip():
        return False
    if declared_home.is_declaration_path(path):
        return True
    norm = _norm(path)
    state_dir = _norm(str(config_root.agentctl_state_dir()))
    agentctl_dir = _norm(str(config_root.agentctl_dir()))
    return norm == state_dir or norm.startswith(state_dir + "/") or \
        norm == agentctl_dir or norm.startswith(agentctl_dir + "/")


_LAUNCH_SURFACE_SEGMENTS = (
    "Library/LaunchAgents",
    "Library/LaunchDaemons",
    ".config/systemd/user",
)


def is_launch_surface(path: str) -> bool:
    """True iff `path` is under a persistent-launch-registration surface: a
    macOS LaunchAgent/LaunchDaemon directory or a systemd user-unit
    directory. A grant reaching here could make a spawned child install
    something that runs again after this session ends."""
    if not isinstance(path, str) or not path.strip():
        return False
    norm = _norm(path)
    home_norm = _norm(str(Path.home()))
    for seg in _LAUNCH_SURFACE_SEGMENTS:
        target = _norm(f"{home_norm}/{seg}")
        if norm == target or norm.startswith(target + "/"):
            return True
    return False


def add_dir_is_or_contains_launch_surface(path: str) -> bool:
    """True iff an add_dir grant of `path` is under a launch surface
    (`is_launch_surface`'s own direction) OR IS/CONTAINS one — an ancestor
    of `~/Library/LaunchAgents` etc. — mirroring
    `add_dir_is_or_contains_protected_root`'s both-directions shape: a
    write add_dir at either end of that relationship hands a spawned child
    a path from which a launch-surface file is reachable via `Edit`."""
    if not isinstance(path, str) or not path.strip():
        return False
    if is_launch_surface(path):
        return True
    norm = _norm(path)
    prefix = norm if norm == "/" else norm + "/"
    home_norm = _norm(str(Path.home()))
    for seg in _LAUNCH_SURFACE_SEGMENTS:
        target = _norm(f"{home_norm}/{seg}")
        if target.startswith(prefix):
            return True
    return False


_CRONTAB_LIST_ONLY_OPERANDS = ["-l"]

_REDIRECT_OPERATOR = re.compile(r"^\d*(?:>>?|<|>&|<&)\d*-?$")


def _without_redirections(operands: list[str]) -> list[str]:
    """`operands` minus shell redirections, as `segments` leaves them: a
    fd-number token (`2`) before an operator, the operator (`>`, `>>`, `<`,
    `>&`), and the target it names. `segments` splits `2>&1` at the `&`,
    so `crontab -l 2>&1` arrives as operands `-l 2 >`; without this, a
    list-only call with any redirect read as a write mode (B3 residue)."""
    kept: list[str] = []
    i = 0
    while i < len(operands):
        tok = operands[i]
        if tok.isdigit() and i + 1 < len(operands) and _REDIRECT_OPERATOR.match(operands[i + 1]):
            i += 1
            continue
        if _REDIRECT_OPERATOR.match(tok):
            i += 1 if tok.endswith(("&", "-")) or re.search(r"\d$", tok) else 2
            continue
        kept.append(tok)
        i += 1
    return kept


def is_crontab_target(command: str) -> bool:
    """True iff `command` invokes `crontab` in a mode that can WRITE the
    crontab (edit / install-from-file / install-from-stdin / remove) — the
    third launch surface, named by program rather than by path (crontab has
    no file target a plan-authored rule could point at).

    `crontab -l` (list) is read-only and must never fire (round-2 finding
    B3): the prior bare-regex match fired on `crontab -l` the same as on
    `crontab -e`, since it only checked for the word "crontab" bounded by a
    separator, never the mode that follows it. Determined per-segment via
    `iter_candidate_programs` (the same wrapper/wrong-candidate handling
    every other program check in this module uses) so `crontab` must be the
    actual PROGRAM of a segment — not merely a word appearing in the
    command, e.g. inside `which crontab` or a quoted `echo "crontab"`."""
    if not isinstance(command, str):
        return False
    for seg in bash_write_targets.segments(command):
        for name, operands in iter_candidate_programs(seg):
            if name != "crontab":
                continue
            if _without_redirections(operands) == _CRONTAB_LIST_ONLY_OPERANDS:
                continue
            return True
    return False


_PROTECTED_ROOTS_ENV_RELATIVE = ("~",)


def protected_roots() -> list[str]:
    """The roots an add_dir grant may never be, or contain: `$HOME`,
    `$CLAUDE_AGENT_HOME`, `~/.claude`, and the agentctl state dir. Returned
    as normalized absolute path strings.

    `~/.claude` is named explicitly (finding S1), not only via
    `harness_config_root()`: on an isolated machine (`CLAUDE_CONFIG_DIR` set
    to `~/.claude-agent`) that accessor resolves away from `~/.claude`
    entirely, yet `~/.claude` commonly still exists as the legacy/personal
    root and must stay protected regardless of which root the running
    harness happens to be reading from."""
    return [
        _norm(str(Path.home())),
        _norm(str(config_root.legacy_home())),
        _norm(str(config_root.agent_home())),
        _norm(str(config_root.harness_config_root())),
        _norm(str(config_root.agentctl_state_dir())),
    ]


def add_dir_is_or_contains_protected_root(path: str) -> bool:
    """True iff an add_dir grant of `path` IS a protected root, or CONTAINS
    one (an ancestor of a protected root) — either direction hands a
    spawned child write access to agent-home-level state. Does not itself
    check the opposite containment (`path` UNDER a protected root); that is
    `add_dir_under_protected_root` below, checked separately because the
    validator treats "under ~/.claude" as always-refused regardless of mode
    while "contains a protected root" is refused for a WRITE add_dir."""
    if not isinstance(path, str) or not path.strip():
        return False
    norm = _norm(path)
    # `norm` is always POSIX-absolute (starts with "/"); the ancestor prefix
    # is `norm` itself only when norm == "/" (its own trailing slash), else
    # `norm + "/"` — using `norm + "/"` unconditionally breaks at the
    # filesystem root, since "//" is not a prefix of any real path, silently
    # letting an add_dir of "/" (which contains every protected root) pass.
    # Both sides are casefolded (finding S2) so a case-insensitive-filesystem
    # variant (`.Claude`, `.GIT`) matches the same as the lowercase form.
    norm_cf = norm.casefold()
    prefix_cf = norm_cf if norm_cf == "/" else norm_cf + "/"
    for root in protected_roots():
        root_cf = root.casefold()
        if norm_cf == root_cf or root_cf.startswith(prefix_cf):
            return True
    return False


def add_dir_under_protected_root(path: str) -> bool:
    """True iff `path` is under `~/.claude` or the agentctl state dir
    specifically — refused in EITHER add_dir mode (read or write), unlike
    the broader protected-root containment check above which only bites a
    write add_dir."""
    if not isinstance(path, str) or not path.strip():
        return False
    norm_cf = _norm(path).casefold()
    for root in (
        _norm(str(config_root.legacy_home())),
        _norm(str(config_root.harness_config_root())),
        _norm(str(config_root.agentctl_state_dir())),
    ):
        root_cf = root.casefold()
        if norm_cf == root_cf or norm_cf.startswith(root_cf + "/"):
            return True
    return False


# --- claude / agentctl program detection ------------------------------------

_WRAPPER_TOKENS = frozenset({
    "env", "npx", "bunx", "exec", "nohup", "timeout", "command",
    "sudo", "doas", "xargs", "eval", "time", "nice", "stdbuf",
    "setsid", "ionice", "chrt", "taskset", "unbuffer", "flock",
})
INTERPRETER_RE = re.compile(r"^python[0-9.]*$")

# Two-token package-runner wrapper forms (round-6, S2-adjacent finding): a
# package manager's own subcommand -- not the manager token itself -- is what
# turns it into a bunx/npx-equivalent launcher (`pnpm dlx`, `pnpm exec`,
# `yarn dlx`); `pnpm install`/`pnpm run build` are ordinary, non-wrapping
# invocations and must not be stripped. Keyed by the (casefolded) leading
# token, value is the set of (casefolded) SECOND tokens that make it a
# wrapper.
_TWO_TOKEN_WRAPPER_VERBS: dict[str, frozenset[str]] = {
    "pnpm": frozenset({"dlx", "exec"}),
    "yarn": frozenset({"dlx"}),
}

# agentctl subcommands that exercise USER authority — approving a plan,
# resolving a permission request, closing out a session, etc. A grant that
# lets a spawned child invoke any of these bypasses the coordination spine
# entirely: the child could self-approve its own plan or self-grant its own
# permission request. Read-only introspection verbs (status, plan-render,
# stage-grants, plan-grants, grant-stats, question-list, question-check,
# order-list) are deliberately NOT in this set.
AGENTCTL_USER_AUTHORITY_VERBS = frozenset({
    "start", "reset", "approve", "resolve-permission", "resolve", "reject",
    "accept", "risk-accept", "accept-protected-grant", "plan-review", "code-review", "stage-review",
    "confirm-delivery", "present-plan", "submit-plan", "dispatch",
    "record-result", "record-landing", "verify-final", "replan", "close", "fire-acknowledge",
    "block", "unblock", "drive", "push-subplan", "pop-subplan", "task-reset",
    "declare", "investigate", "critique", "normalize", "difficulty-open",
    "difficulty-close", "partition",
    "partition-units", "order-submit", "order-agree", "order-challenge-dismiss", "next-stage", "adopt-escalation", "plugin-activate", "plugin-deactivate",
    "plugin-record", "mandate-grant", "mandate-limits", "mandate-extend", "mandate-resume",
    "mandate-retry", "plan-convert-live", "plan-edit", "pr-round", "close-child",
    "approve-subplan", "approve-resources", "condition-decide",
})


# Wrapper -> the set of its own short flags that consume a SEPARATE following
# token as their value (as opposed to a boolean flag, or a flag whose value is
# conventionally attached with no space, e.g. `-o0`). Finding B1: the prior
# form stopped at the wrapper token itself and left the flag's own value
# token (`-n 5`'s `5`, `-u root`'s `root`) as the apparent "program name",
# so a rule like `Bash(nice -n:*)` validated the flag token `-n` against
# every downstream check (find/write-capable/interpreter/...) instead of the
# real program the wildcard could still admit — none of those checks fire on
# a bare flag, so the rule was silently accepted. Consuming the flag AND its
# value here makes such a rule reduce to a bare wrapper with no operand,
# which the caller (`grants.validate_rule`) already refuses outright.
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-p", "-r", "-h"}),
    "doas": frozenset({"-u"}),
    "nice": frozenset({"-n"}),
    "ionice": frozenset({"-c", "-n", "-p", "-t"}),
    "chrt": frozenset({"-p"}),
    "taskset": frozenset({"-c", "-p"}),
    "time": frozenset({"-o", "-f"}),
    "xargs": frozenset({"-n", "-P", "-I", "-a", "-d", "-E", "-L", "-s", "-x"}),
    "flock": frozenset({"-w"}),
    "unbuffer": frozenset({"-p"}),
}


_BARE_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def strip_wrappers(
    tokens: list[str], *, assignment_names: list[str] | None = None
) -> list[str]:
    """Drop a leading run of wrapper tokens (`env FOO=bar`, `npx`, `exec`,
    `nohup`, `timeout 30`, `command`, `sudo -u x`, `nice -n 5`, `pnpm dlx`,
    ...) so the real program name surfaces. A leading run of BARE
    `KEY=VALUE` tokens (no `env` keyword — ordinary shell syntax, e.g.
    `ANTHROPIC_BASE_URL=https://x claude ...`) is stripped first: without
    this, `iter_candidate_programs`'s "nothing stripped" branch trusts
    `stripped[0]` alone, and that token is the assignment itself, not the
    program — hiding the real invocation from every consumer of this
    function (`is_claude_program`, `agentctl_invocation_verb`, ...), not
    only the one that happened to notice (finding B2). `env` consumes any
    leading `KEY=VALUE` assignments and a `-i`/`-u NAME` flag form; `timeout`
    consumes its duration operand; a two-token package-runner form
    (`_TWO_TOKEN_WRAPPER_VERBS`, e.g. `pnpm dlx`/`pnpm exec`/`yarn dlx`)
    consumes both tokens; every other wrapper in `_WRAPPER_TOKENS` consumes
    its own known separate-value flags (`_WRAPPER_VALUE_FLAGS`) together
    with their value token, and any other `-`-prefixed token as a
    boolean/attached flag, stopping at the first non-flag token (the real
    program). Every comparison against a known wrapper spelling casefolds
    `tok` first (finding S2-adjacent, round 6): on a case-insensitive
    filesystem (macOS default) a differently-cased spelling resolves to the
    same real binary, so `Sudo -u root` must be recognized exactly like
    `sudo -u root`.

    When `assignment_names` is passed, every environment-variable NAME this
    call strips away (a leading bare `KEY=VALUE`, or one passed to an `env`
    wrapper) is appended to it — a single source of truth for "what env did
    this command inject" so a caller deciding whether an injected variable
    is safe reads the SAME parse this function already performs, rather
    than a second, independently-drifting regex (review round 2, root
    cause: the resolver silently discarded these tokens with no record for
    any caller to inspect)."""
    i = 0
    n = len(tokens)
    while i < n and _BARE_ENV_ASSIGNMENT_RE.match(tokens[i]):
        if assignment_names is not None:
            assignment_names.append(tokens[i].split("=", 1)[0])
        i += 1
    while i < n:
        tok = tokens[i]
        tok_cf = tok.casefold()
        if tok_cf == "env":
            i += 1
            while i < n and ("=" in tokens[i] or tokens[i].startswith("-")):
                if tokens[i].startswith("-u") and tokens[i] == "-u":
                    i += 1  # consume the flag's separate NAME operand too
                elif assignment_names is not None and "=" in tokens[i] and not tokens[i].startswith("-"):
                    assignment_names.append(tokens[i].split("=", 1)[0])
                i += 1
            continue
        if tok_cf == "timeout":
            i += 1
            while i < n and (tokens[i].startswith("-") or re.match(r"^[0-9.]+[smhd]?$", tokens[i])):
                i += 1
            continue
        two_token_verbs = _TWO_TOKEN_WRAPPER_VERBS.get(tok_cf)
        if two_token_verbs is not None and i + 1 < n and tokens[i + 1].casefold() in two_token_verbs:
            i += 2
            continue
        if tok_cf in _WRAPPER_TOKENS:
            value_flags = _WRAPPER_VALUE_FLAGS.get(tok_cf, frozenset())
            i += 1
            while i < n and tokens[i].startswith("-"):
                if tokens[i] in value_flags:
                    i += 2  # consume the flag AND its separate value token
                else:
                    i += 1  # boolean flag, or a value attached with no space
            continue
        break
    return tokens[i:]


def program_name(token: str) -> str:
    """The basename of a program token, stripping a leading absolute/relative
    path so `/usr/bin/python3`, `./scripts/agentctl-cli.py`, and `python3`
    are all recognized the same way."""
    return token.rsplit("/", 1)[-1]


def iter_candidate_programs(tokens: list[str]) -> list[tuple[str, list[str]]]:
    """Every position in the wrapper-stripped tail that could be the REAL
    invoked program, paired with the tokens following it, as
    `(casefolded_basename, operand_tokens)`.

    `strip_wrappers` only ever consumes a wrapper's own known dash-flags and
    (for `env`/`timeout`) their bespoke operand forms — an unlisted
    value-flag (`timeout -s KILL`) or a wrapper's own mandatory positional
    operand (`flock <lockfile>`) is left in `stripped[0]`, which is NOT the
    real program. Every classifier that trusted `stripped[0]` alone was
    fooled by such a shape (review finding B-NEW).

    Mirrors `is_claude_program`'s original "fail toward identification"
    pattern, generalized into one shared helper so no future wrapper shape
    can reopen the hole for a single classifier only: when NOTHING was
    stripped (`tokens` itself is the direct invocation, unwrapped) trust
    `stripped[0]` alone — scanning further would misread the command's OWN
    trailing arguments as candidate programs, which is not the ambiguity
    this function exists to resolve. Only once at least one wrapper token
    was actually consumed does an unrecognized leading token become
    suspect, so every non-flag position in the remaining tail is offered as
    a candidate. A caller loops these and accepts on the first match, so a
    benign wrapped command (`nice -n 5 git log`) is unaffected — none of
    its candidates match any refused shape."""
    stripped = strip_wrappers(tokens)
    if not stripped:
        return []
    if len(stripped) == len(tokens):
        return [(program_name(stripped[0]).casefold(), stripped[1:])]
    return [
        (program_name(stripped[j]).casefold(), stripped[j + 1:])
        for j in range(len(stripped))
        if not stripped[j].startswith("-")
    ]


_CLAUDE_PROGRAM_NAMES = frozenset({"claude", "claude-code"})

# Round-2 finding (rereview B1' item 1): a basename-only check misses the real
# `claude` binary invoked by its install path or launcher wrapper -- a
# per-version `.../claude/versions/<ver>` binary, the bundled npm package's
# `node .../@anthropic-ai/claude-code/cli.js` entry point, or an `npx
# @anthropic-ai/claude-code[@tag]` launch -- none of whose LAST path segment
# is `claude`/`claude-code`, so `program_name` alone never catches them. A
# plain substring probe (not a path-shaped match) deliberately: the marker
# must survive appearing anywhere in the token, including with a trailing
# `@<tag>` (npx) or as a middle path segment (the versions directory).
_CLAUDE_INSTALL_PATH_MARKERS = ("/claude/versions/", "@anthropic-ai/claude-code")


def _is_claude_install_path(token: str) -> bool:
    tok_cf = token.casefold()
    return any(marker in tok_cf for marker in _CLAUDE_INSTALL_PATH_MARKERS)


def is_claude_program(tokens: list[str]) -> bool:
    """True iff, after stripping wrapper tokens, the leading program token is
    `claude` in any spelling (bare, absolute path, a `claude-code` alias, an
    npm-scoped `@anthropic-ai/claude-code` package name — whose basename per
    `program_name` is `claude-code` — or via a wrapper; finding B1), OR any
    remaining token names the real binary by its install path or launcher
    form (round 2, finding B1' item 1 — see `_CLAUDE_INSTALL_PATH_MARKERS`).

    A wrapper's own options (`nice -n 5`, `sudo -u x`, `stdbuf -o0`) are not
    parsed per wrapper, so once any wrapper was stripped, `claude`/`claude-code`
    anywhere in the remaining tokens counts: fail toward refused. Casefolded
    (round 6) so a `Claude`/`CLAUDE` spelling variant is caught the same as
    the lowercase form. Program identification itself goes through the
    shared `iter_candidate_programs` (finding B-NEW) — the pattern this
    function originated."""
    stripped = strip_wrappers(tokens)
    if not stripped:
        return False
    if any(_is_claude_install_path(t) for t in stripped):
        return True
    return any(prog in _CLAUDE_PROGRAM_NAMES for prog, _ in iter_candidate_programs(tokens))


def agentctl_invocation_verb(tokens: list[str]) -> tuple[bool, str | None]:
    """`(invokes_agentctl, verb)` — `invokes_agentctl` is True iff `tokens`
    (after stripping wrapper tokens) invokes agentctl in either spelling this
    repo supports (`python3 -m agentctl <verb>`, or an entry-point script
    `.../agentctl-cli.py <verb>`); `verb` is the token immediately following,
    or `None` when no such token is present at all (a BARE invocation naming
    no verb, e.g. `python3 -m agentctl` or `agentctl-cli.py` alone).

    `invokes_agentctl is True and verb is None` matters on its own: a
    wildcarded rule built from such a bare invocation (`Bash(python3 -m
    agentctl:*)`) covers EVERY verb at materialization time, including a
    user-authority one, even though no single verb token is present in the
    rule text for `agentctl_user_authority_call` below to match against.

    The interpreter check matches any `python[0-9.]*` name (including a
    venv-path interpreter like `/home/x/.venv/bin/python3`), not only the
    literal `python3` spelling, so a grant cannot dodge this refusal by
    naming a differently-versioned or venv-relative interpreter.

    Loops `iter_candidate_programs` (finding B-NEW) rather than trusting
    only the leading stripped token, so a wrapper whose own operand left the
    wrong token in position 0 (`flock <lockfile>`, `timeout -s KILL`)
    cannot hide an agentctl invocation at a later position."""
    for prog_cf, rest in iter_candidate_programs(tokens):
        if INTERPRETER_RE.match(prog_cf):
            if len(rest) >= 2 and rest[0] == "-m" and rest[1] == "agentctl":
                return True, (rest[2] if len(rest) >= 3 else None)
            if rest and program_name(rest[0]).casefold().endswith("agentctl-cli.py"):
                return True, (rest[1] if len(rest) >= 2 else None)
            continue
        if prog_cf.endswith("agentctl-cli.py"):
            return True, (rest[0] if rest else None)
    return False, None


def agentctl_user_authority_call(tokens: list[str]) -> str | None:
    """If `tokens` invokes agentctl (see `agentctl_invocation_verb`) and
    names a user-authority verb, returns that verb; else `None`. Deliberately
    does NOT flag a bare, verb-less agentctl invocation — that is
    `agentctl_invocation_verb`'s own `(True, None)` case, checked separately
    by `grants.validate_rule` against a rule's wildcard suffix, since a bare
    invocation names no verb for THIS function to recognize as unsafe."""
    invokes, verb = agentctl_invocation_verb(tokens)
    if not invokes:
        return None
    if verb in AGENTCTL_USER_AUTHORITY_VERBS:
        return verb
    return None


# --- settings-channel programs -----------------------------------------------

# Programs whose entire purpose is to write or install into a live settings
# surface. Refused in EVERY invocation form (bare, absolute path, via a
# wrapper) regardless of arguments — there is no safe argument subset for a
# program whose job is to mutate the harness's own permission/hook wiring.
# `scripts/tests/test_stage_grants.py::SETTINGS_REFERENCE_CLASSIFICATION`
# is the committed, self-testing classification of every script this repo's
# own settings-file references touch, so a newly added settings-writing
# script fails that test until it is added here too. `apply-mcp-local.sh` stays
# although it no longer names a settings file: it registers MCP servers into the
# harness's user-scope config, i.e. it chooses which commands the harness starts.
SETTINGS_CHANNEL_PROGRAMS = frozenset({
    "apply-settings.sh",
    "apply-mcp-local.sh",
    "install-reminder-hooks.sh",
    "set-context-cap.sh",
    "migrate-to-isolated.sh",
    "setup-symlinks.sh",
    "sync-instructions-repo.sh",
})


def is_settings_channel_program(tokens: list[str]) -> bool:
    """True iff, after stripping wrapper tokens, the leading program token's
    basename is a known settings-channel program — matched regardless of an
    interpreter prefix (`bash apply-settings.sh`), a relative or absolute
    path, or further arguments.

    Loops `iter_candidate_programs` (finding B-NEW) rather than trusting
    only the leading stripped token, so a wrapper whose own operand left the
    wrong token in position 0 (`flock <lockfile>`, `timeout -s KILL`)
    cannot hide a settings-channel program at a later position."""
    for prog, rest in iter_candidate_programs(tokens):
        if prog in SETTINGS_CHANNEL_PROGRAMS:
            return True
        # `bash <script>` / `sh <script>`: the interpreter is the candidate
        # token, the script is the next one.
        if prog in ("bash", "sh") and rest:
            if program_name(rest[0]).casefold() in SETTINGS_CHANNEL_PROGRAMS:
                return True
        if INTERPRETER_RE.match(prog) and rest:
            if program_name(rest[0]).casefold() in SETTINGS_CHANNEL_PROGRAMS:
                return True
    return False
