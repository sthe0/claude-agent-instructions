"""Delivery proof beside session state. The independent hook and engine
serialize publication and keep one current proof per action. The latest
proof is also at the top level for older readers. New proofs identify the
entire presentation, including its timestamp, grants and handoff version.
A delivery proof alone never records a user decision.

`read_stamp` fails OPEN at the file-I/O layer: absent, corrupt, truncated,
non-dict, or missing-key content all resolve to None, uniformly, with no
distinction surfaced to the caller. The caller (gates.py) is what turns that
None into a block — the one deliberate fail-CLOSED inversion in this design,
justified there, not here: this module only ever reports "no positive fact is
available," never *why*.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

# The two legal values of DeliveryStamp.source: "hook" is a positive out-of-band
# verification; "override" is the human escape (cmd_confirm_delivery). Exported
# so cli.py/gates.py check membership against one definition instead of
# re-typing the literal strings.
SOURCE_HOOK = "hook"
SOURCE_OVERRIDE = "override"
SOURCE_CHANNEL = "channel"
DELIVERY_STAMP_SOURCES = (SOURCE_HOOK, SOURCE_OVERRIDE, SOURCE_CHANNEL)
CHANNEL_EVENT = "channel_delivery"


def has_answered_channel_delivery(history, *, kind: str, sha256: str, plan_sha256: str | None) -> bool:
    """Whether the engine's own history records an answered channel delivery of
    exactly these bytes — the only thing that makes a `channel` stamp valid."""
    return any(
        h.get("event") == CHANNEL_EVENT and h.get("source") == SOURCE_CHANNEL
        and h.get("answered") is True and h.get("kind") == kind
        and h.get("sha256") == sha256 and h.get("plan_sha256") == plan_sha256
        for h in history
    )

# The closed set of reasons a HUMAN may give for taking the override escape.
# Typed rather than left to `note` because a free-text note is not aggregable:
# on this machine 3 of the first 5 stamps were overrides and nothing recorded
# WHY, so an escape designed as a rare exception had silently become the normal
# path and no one could see it. "hook_not_installed x N" is a work item; N notes
# are an archive nobody reads.
ESCAPE_HOOK_NOT_INSTALLED = "hook_not_installed"
ESCAPE_HOOK_NOT_FIRED = "hook_not_fired"
ESCAPE_TRANSCRIPT_UNVERIFIABLE = "transcript_unverifiable"
ESCAPE_DELIVERED_OUT_OF_BAND = "delivered_out_of_band"
# The residual class. A closed set without one does not eliminate the unforeseen
# case — it pushes it into the nearest wrong bucket and corrupts exactly the
# counts the field exists to produce.
ESCAPE_OTHER = "other"
DELIVERY_ESCAPE_REASONS = (
    ESCAPE_HOOK_NOT_INSTALLED,
    ESCAPE_HOOK_NOT_FIRED,
    ESCAPE_TRANSCRIPT_UNVERIFIABLE,
    ESCAPE_DELIVERED_OUT_OF_BAND,
    ESCAPE_OTHER,
)


@dataclass
class DeliveryStamp:
    """One verified-delivery fact, bound to the plan version and rendering it
    verifies. `plan_sha256`/`rendering_sha256` mirror PlanPresentation's own
    bindings so gates.plan_presentation_blockers can require an exact match
    between "what was presented" and "what was verified delivered" without
    this module importing state.py. `source` is "hook" for a positive
    out-of-band verification (the delivery hook confirmed the rendering's
    bytes reached the transcript) or "override" for the human escape
    (`confirm-delivery`); `by`/`note`/`escape_reason` are populated only for
    "override". `escape_reason` is one of DELIVERY_ESCAPE_REASONS — the typed
    half of the escape, next to `note`'s explanatory half."""
    plan_path: str
    plan_sha256: str
    rendering_sha256: str
    verified_ts: float
    source: str
    by: str = ""
    note: str = ""
    escape_reason: str = ""
    kind: str = ""
    presentation_id: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "DeliveryStamp":
        # Every optional field is read with .get so a stamp written before that
        # field existed still loads — the reader stays as fail-open as the
        # module docstring promises. The .get here is the OTHER half of adding a
        # field: a dataclass default alone would make every stamp round-trip
        # through this reader with the value silently dropped, so the report the
        # field exists to feed would show nothing, forever, and look correct.
        return cls(
            plan_path=d["plan_path"],
            plan_sha256=d["plan_sha256"],
            rendering_sha256=d["rendering_sha256"],
            verified_ts=d["verified_ts"],
            source=d["source"],
            by=d.get("by", ""),
            note=d.get("note", ""),
            escape_reason=d.get("escape_reason", ""),
            kind=d.get("kind", ""),
            presentation_id=d.get("presentation_id", ""),
        )


def presentation_id(receipt) -> str:
    payload = json.dumps(asdict(receipt), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def bound_stamp(receipt, *, verified_ts: float, source: str, **fields) -> DeliveryStamp:
    return DeliveryStamp(
        receipt.plan_path, receipt.plan_sha256, receipt.rendering_sha256,
        verified_ts, source, kind=receipt.kind, presentation_id=presentation_id(receipt), **fields)


def changed_fields(stamp: DeliveryStamp, receipt) -> list[str]:
    reasons = [name for name in ("plan_path", "plan_sha256", "rendering_sha256")
               if getattr(stamp, name) != getattr(receipt, name)]
    if stamp.verified_ts < receipt.presented_ts:
        reasons.append("show time")
    if stamp.kind or stamp.presentation_id:
        if stamp.kind != receipt.kind:
            reasons.append("kind")
        if not reasons and stamp.presentation_id != presentation_id(receipt):
            reasons.append("presentation_id (show time, text, grants, understanding, locale or manifest)")
    return reasons


def matches(stamp: DeliveryStamp | None, receipt) -> bool:
    return stamp is not None and not changed_fields(stamp, receipt)


def stamp_path_for(state_file: Path) -> Path:
    """The sidecar path for a session's state file: `<state_file>.delivery.json`
    (`.json` -> `.delivery.json` via `with_suffix`, e.g. `abc.json` ->
    `abc.delivery.json`). Deriving FROM the already-resolved state file — rather
    than re-deriving a session's root independently — means a caller that used
    `lib.config_root.resolve_agentctl_state_file` to find a session across the
    current/legacy root split inherits that resolution for free: the sidecar
    always sits next to whichever state file was actually found."""
    return state_file.with_suffix(".delivery.json")


def write_stamp(state_file: Path, stamp: DeliveryStamp) -> None:
    """Atomically publish `stamp` as state_file's sidecar.

    mkstemp is created in `state_file.parent` (the TARGET directory) —
    `os.replace` only guarantees atomicity within a single filesystem, so a
    tempfile created under a different mount (e.g. the platform default /tmp)
    could make the replace raise instead of atomically renaming."""
    target = stamp_path_for(state_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    # No lock file to clean up on reset. Only hold the directory lock for
    # the tiny read/replace, never while a hook scans the transcript.
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        data = asdict(stamp)
        if stamp.kind:
            previous = _read(target)
            by_kind = previous.get("by_kind")
            if not isinstance(by_kind, dict):
                by_kind = {}
            prior = by_kind.get(stamp.kind)
            if (stamp.source == SOURCE_HOOK and stamp.presentation_id and isinstance(prior, dict)
                    and prior.get("source") == SOURCE_HOOK
                    and prior.get("presentation_id") == stamp.presentation_id
                    and {**prior, "verified_ts": stamp.verified_ts} == data
                    and isinstance(prior.get("verified_ts"), (float, int))):
                # The answer ledger uses this timestamp as its lower bound.
                # Observing the same turn again must not invalidate an answer.
                data["verified_ts"] = min(prior["verified_ts"], stamp.verified_ts)
            by_kind[stamp.kind] = dict(data)
            data["by_kind"] = by_kind
        _publish(target, data)
    finally:
        os.close(directory)


def _publish(target: Path, data: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=target.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read(target: Path) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def read_stamp(state_file: Path, *, kind: str | None = None) -> DeliveryStamp | None:
    """Read an action's proof or, by default, the last published stamp."""
    data = _read(stamp_path_for(state_file))
    if kind and data.get("kind") and data["kind"] != kind:
        proofs = data.get("by_kind")
        data = proofs.get(kind) if isinstance(proofs, dict) else None
        if not isinstance(data, dict) or data.get("kind") != kind:
            return None
    try:
        stamp = DeliveryStamp.from_dict(data)
        if (type(stamp.verified_ts) not in (float, int)
                or not math.isfinite(stamp.verified_ts)
                or any(not isinstance(value, str) for field, value in vars(stamp).items()
                       if field != "verified_ts")):
            return None
        return stamp
    except (KeyError, TypeError, OverflowError):
        return None


def delete_stamp(state_file: Path) -> None:
    """Remove a session's delivery sidecar, if present. Called by `agentctl
    reset` for HYGIENE only — a stale stamp cannot silently clear a later
    task's gate because the gate binds on plan_sha256/rendering_sha256, and a
    reset task gets a fresh plan. Deleting it anyway avoids leaving an orphaned
    file around and avoids any confusion from `status`/debugging output that
    would otherwise show a stamp for a task that no longer exists. Best-effort:
    a missing file or a permission error is not this command's problem to
    surface."""
    target = stamp_path_for(state_file)
    try:
        target.unlink()
    except OSError:
        pass
