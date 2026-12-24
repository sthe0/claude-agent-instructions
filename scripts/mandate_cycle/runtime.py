"""Select the unattended client's environment once per cycle, outside any interactive session."""

from __future__ import annotations

import os
import re
import shutil
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from lib import opencode_cost, opencode_env, opencode_spawn
from lib.runtime_models import HOST_CLAUDE, HOST_OPENCODE

SELECTOR = Path(__file__).resolve().parent / "launcher"
LAUNCHER_ENV = "AGENT_MANDATE_CLAUDE_LAUNCHER"
# A manual invocation may inherit an unrelated root, a child or an OpenCode hook.
SESSION_KEYS = frozenset({
    "CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID", "AGENTCTL_OWN_SESSION",
    "AGENTCTL_ROOT_SESSION_ID", "AGENTCTL_ROOT_HOST", "AGENTCTL_NORM_HANDOFF",
    "AGENTCTL_RUNTIME_HOST", "AGENTCTL_RUNTIME_HOST_VERSION", "AGENT_RECURSION_DEPTH",
    "AGENT_LINEAGE_IDS", "AGENTCTL_OPENCODE_MODEL", "TMUX_PANE",
    "CLAUDE_MANDATE_LAUNCHER", LAUNCHER_ENV,
})
MODEL_ID = re.compile(r"[\w.-]+/[\w][\w./:#-]*")


class ConfigurationError(ValueError):
    """The service cannot safely select a client from its configuration."""


@dataclass(frozen=True)
class Runtime:
    host: str = HOST_CLAUDE
    launcher: str | None = None
    model: str | None = None


def requires_receipt(client: dict | None) -> bool:
    """The client without a native dollar cap must report every dispatch's actual cost."""
    return bool(client and client["runtime"] == HOST_OPENCODE)


def load(candidate: Path | None = None) -> Runtime:
    """An explicit file is authoritative. Only an absent file uses the original selector."""
    directory = Path.home() / ".config" / "agent-debt-cycle"
    config = candidate if candidate is not None else directory / "runtime.toml"
    selector = directory / "launcher"
    try:
        if candidate is not None or config.exists() or config.is_symlink():
            with config.open("rb") as stream:
                data = tomllib.load(stream)
            if set(data) - {"runtime", "model", "launcher"} or "runtime" not in data:
                raise ConfigurationError("Expected runtime and optional model or launcher in runtime.toml")
        elif selector.exists() or selector.is_symlink():
            data = {"runtime": HOST_CLAUDE, "launcher": selector.read_text(encoding="utf-8").rstrip("\n")}
        else:
            return Runtime()
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError("Cannot read the nightly runtime configuration") from exc
    host = data["runtime"]
    launcher, model = data.get("launcher"), data.get("model")
    if host not in (HOST_CLAUDE, HOST_OPENCODE):
        raise ConfigurationError("Expected runtime = \"claude\" or \"opencode\"")
    if launcher is not None and (host != HOST_CLAUDE or not isinstance(launcher, str)
                                 or not re.fullmatch(r"claude(?:-[a-zA-Z0-9][a-zA-Z0-9._-]*)?", launcher)):
        raise ConfigurationError("Only a local Claude launcher name is valid for runtime = \"claude\"")
    if model is not None and (host != HOST_OPENCODE or not isinstance(model, str)
                              or not MODEL_ID.fullmatch(model)):
        raise ConfigurationError("Only runtime = \"opencode\" takes a provider/model override")
    return Runtime(host, launcher, model)


def _path_without_selector() -> str:
    installed = Path.home() / "claude-agent-instructions/scripts/mandate_cycle/launcher"
    selectors = {SELECTOR, installed.resolve()}
    return os.pathsep.join(p for p in os.get_exec_path() if p and Path(p).resolve() not in selectors)


@contextmanager
def activated(client: Runtime):
    """Install only the selected runtime for the CLI's synchronous run and restore its caller."""
    path = _path_without_selector()
    settings = {}
    if client.host == HOST_OPENCODE:
        if not shutil.which("opencode", path=path):
            path = str(Path.home() / ".opencode/bin") + os.pathsep + path
        settings["AGENTCTL_RUNTIME_HOST"] = HOST_OPENCODE
        if client.model:
            settings["AGENT_OPENCODE_MODEL_MEDIUM"] = client.model
    elif client.launcher:
        path = str(SELECTOR) + os.pathsep + path
        settings[LAUNCHER_ENV] = client.launcher
    settings["PATH"] = path
    old = {key: os.environ.get(key) for key in SESSION_KEYS.union(settings)}
    try:
        for key in SESSION_KEYS:
            os.environ.pop(key, None)
        os.environ.update(settings)
        yield
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def tool_env() -> dict[str, str]:
    """Git, checks (including a child's check-item) and pytest have no bound host."""
    env = {k: v for k, v in os.environ.items() if k not in SESSION_KEYS}
    env.pop("AGENT_OPENCODE_MODEL_MEDIUM", None)
    env["PATH"] = _path_without_selector()
    return env


def preflight(client: Runtime) -> dict:
    """Local validation only. Never run a model to test its credentials."""
    if client.host == HOST_OPENCODE:
        model = opencode_spawn.resolve_model(None, "medium")
        refused = opencode_spawn.preflight(model)
        prices = opencode_cost.load_prices()
        tiers = {"medium": model, "low": opencode_env.model_setting("low")}
        report = {"runtime": client.host, "model": model, "ok": refused is None,
                  "local_price_rows": {tier: bool(name and name.partition("/")[2] in prices)
                                       for tier, name in tiers.items()}}
        if refused:
            report.update(reason=refused.code, detail=refused.detail)
        elif not model or not MODEL_ID.fullmatch(model):
            report.update(ok=False, reason="no-model", detail="Expected a provider/model for the medium tier")
        else:
            config = opencode_env.provider_config() or {}
            providers = config.get("providers") or config.get("provider")
            if providers and model.partition("/")[0] not in providers:
                report.update(ok=False, reason="wrong-provider", detail="No configured provider for this model")
            elif {"store", "schema"} & opencode_cost.p6_missing():
                report.update(ok=False, reason="no-cost-store",
                              detail="The pinned mechanisms probe needs P6 store and schema evidence for accounting")
        return report
    report = {"runtime": client.host, "launcher": client.launcher or "claude", "ok": True}
    if not shutil.which("claude"):
        report.update(ok=False, reason="no-binary", detail="claude is not on PATH")
    elif client.launcher:
        target = Path.home() / ".local/bin" / client.launcher
        if not target.is_file() or not os.access(target, os.X_OK) or target.samefile(SELECTOR / "claude"):
            report.update(ok=False, reason="no-launcher", detail="Claude launcher is unavailable or recursive")
    return report
