"""Standing-mandate rules: the pure, decidable half of the background debt cycle.

Difficulty removed: a standing authority the user grants once is only as safe as the
bounds on it, and a bound enforced by a model's judgement is a suggestion. Everything
here is decidable from observable inputs -- the mandate record, spend rows, the label
log, issue and pull-request JSON, a diff's name-status lines -- so it lives in one
module that does no I/O and reads no clock (`now` is always a parameter). The I/O half
(files, the cycle lock, events) is `mandate_store`; the model supplies only perception
(triage verdicts, the fix, the review) and never decides a bound.

The purity contract is tested: no filesystem, process, network or clock reach here.
"""
from __future__ import annotations

import fnmatch
import posixpath
import re
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, Sequence

DEFAULT_MANDATE_ID = "core-debt"
DEFAULT_TERM_DAYS = 14

DEFAULT_LABELS = {"ok": "auto-ok", "no": "auto-no", "veto": "no-auto"}
DOMAIN_LABELS = ("backlog", "difficulty")
UMBRELLA_LABEL = "process-umbrella"
SEVERITY_HIGH_LABEL = "severity:high"

DAY_HOURS = 24
WEEK_HOURS = 7 * 24

DEFAULT_CONSTITUTION = (
    "scripts/agentctl/mandate.py",
    "scripts/agentctl/mandate_store.py",
    "scripts/mandate-cycle.py",
    "scripts/mandate_cycle/",
    "scripts/install-mandate-timer.sh",
    "scripts/tests/test_mandate*.py",
    "scripts/tests/mandate_mutation_control.py",
    "scripts/lib/widening_targets.py",
    "scripts/agentctl/grants.py",
    "scripts/lib/kind_baselines.py",
    "scripts/spawn-specialist.py",
    "scripts/cap-run.sh",
    "scripts/kill-tree.py",
    "scripts/session-isolate.sh",
    "scripts/verify-all.py",
    "scripts/lint-prose-length.py",
    "scripts/check-org-neutral.py",
    "githooks/",
    ".github/",
    "hooks/",
    "scripts/hook-*.py",
)
SETTINGS_GLOB = "settings*.json"
# Like SETTINGS_GLOB, applied whatever a mandate record's own list says: the files that define the
# inline size bound and which lines count towards it, so a cycle item cannot reclassify its own lines.
ATTRIBUTES_BASENAME = ".gitattributes"
FIXED_CONSTITUTION = (
    "scripts/agentctl/inline_class.py",
    "scripts/agentctl/inline_git.py",
    "scripts/inline-measure.py",
    "scripts/inline-size-calibrate.py",
    "docs/operations/inline-size-calibration.json",
    "scripts/agentctl/exempt_paths.py",
    "scripts/agentctl/config.py",
    "config.md",
)

OUTCOMES = ("pr-opened", "failed", "overrun", "declined", "limit")
FAILURE_KINDS = (
    "tests", "review-reject", "constitution", "permission", "org-neutral", "state-tampered",
)
CYCLE_FAILURE_KINDS = ("spawn-error", "infra", "state-tampered")
ITEM_FAILURE_KINDS = ("tests", "review-reject", "constitution", "permission", "org-neutral")
LOCAL_FAILURE_STREAK = 3
RETRY_ALLOWED_EVENT = "retry-allowed"
REFUSED_NOTICE_EVENT = "refused-notice"
EXPIRY_WARN_DAYS = 3


class MandateError(ValueError):
    """A mandate record or a request against it is malformed."""


@dataclass(frozen=True)
class MandateLimits:
    daily_usd: float = 30.0
    weekly_usd: float = 120.0
    max_items: int = 3
    item_usd_cap: float = 15.0
    item_minutes_cap: float = 200.0
    cycle_minutes_cap: float = 375.0
    veto_window_hours: float = 24.0

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise MandateError(f"{f.name} must be a positive number, got {value!r}")
        if int(self.max_items) != self.max_items:
            raise MandateError(f"max_items must be a whole number, got {self.max_items!r}")


LIMIT_FIELDS = tuple(f.name for f in fields(MandateLimits))


@dataclass(frozen=True)
class Mandate:
    id: str
    granted_by: str
    granted_at: str
    expires_at: str
    daily_usd: float
    weekly_usd: float
    max_items: int
    item_usd_cap: float
    item_minutes_cap: float
    cycle_minutes_cap: float
    veto_window_hours: float
    labels: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_LABELS))
    constitution: Sequence[str] = DEFAULT_CONSTITUTION
    paused: bool = False
    breaker_open: bool = False
    breaker_reason: str = ""

    @property
    def limits(self) -> MandateLimits:
        return MandateLimits(**{f.name: getattr(self, f.name) for f in fields(MandateLimits)})

    def to_dict(self) -> dict:
        data = asdict(self)
        data["labels"] = dict(self.labels)
        data["constitution"] = list(self.constitution)
        return data

    @classmethod
    def from_dict(cls, data: Mapping) -> "Mandate":
        names = {f.name for f in fields(cls)}
        required = names - {"labels", "constitution", "paused", "breaker_open", "breaker_reason"}
        missing = sorted(required - set(data))
        if missing:
            raise MandateError(f"mandate record lacks {', '.join(missing)}")
        picked = {k: data[k] for k in names if k in data}
        picked["labels"] = {**DEFAULT_LABELS, **dict(picked.get("labels") or {})}
        picked["constitution"] = tuple(picked.get("constitution") or DEFAULT_CONSTITUTION)
        mandate = cls(**picked)
        mandate.validate()
        return mandate

    def validate(self) -> None:
        """Raise MandateError unless every limit is a positive number and both timestamps
        parse; a record that fails is never loaded, so a damaged file cannot grant defaults."""
        MandateLimits(**{f.name: getattr(self, f.name) for f in fields(MandateLimits)})
        parse_ts(self.granted_at, strict=True)
        parse_ts(self.expires_at, strict=True)


def parse_ts(value, *, strict: bool = False) -> "datetime | None":
    """An ISO-8601 timestamp as an aware UTC datetime; naive input is read as UTC."""
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except (TypeError, ValueError):
            if strict:
                raise MandateError(f"unparsable timestamp {value!r}") from None
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_ts(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def require_slug(value, what: str) -> str:
    """A value that becomes a path component must be a plain slug: no separator, no `..`."""
    if not isinstance(value, str) or not _SLUG.fullmatch(value) or ".." in value:
        raise MandateError(f"{what} must be a plain slug, got {value!r}")
    return value


# --- state transitions (each is the whole effect of one user-facing verb) -------------

def new_mandate(
    mandate_id: str,
    granted_by: str,
    now: datetime,
    limits: MandateLimits = MandateLimits(),
    *,
    term_days: float = DEFAULT_TERM_DAYS,
) -> Mandate:
    require_slug(mandate_id, "mandate id")
    if term_days <= 0:
        raise MandateError(f"term must be positive, got {term_days!r}")
    return Mandate(
        id=mandate_id,
        granted_by=granted_by,
        granted_at=format_ts(now),
        expires_at=format_ts(now + timedelta(days=term_days)),
        **{f.name: getattr(limits, f.name) for f in fields(MandateLimits)},
    )


def extended(mandate: Mandate, now: datetime, days: float) -> Mandate:
    """Push expiry `days` past the later of now and the current expiry."""
    if days <= 0:
        raise MandateError(f"extension must be positive, got {days!r}")
    base = max(now, parse_ts(mandate.expires_at, strict=True))
    return replace(mandate, expires_at=format_ts(base + timedelta(days=days)))


def with_limits(mandate: Mandate, changes: Mapping) -> Mandate:
    """The mandate with only the named limits replaced; each new value must pass MandateLimits."""
    unknown = sorted(set(changes) - set(LIMIT_FIELDS))
    if unknown:
        raise MandateError(f"not a limit: {', '.join(unknown)}")
    changed = replace(mandate, **dict(changes))
    changed.validate()
    return changed


def stopped(mandate: Mandate) -> Mandate:
    return replace(mandate, paused=True)


def resumed(mandate: Mandate) -> Mandate:
    return replace(mandate, paused=False, breaker_open=False, breaker_reason="")


def breaker_opened(mandate: Mandate, reason: str) -> Mandate:
    return replace(mandate, breaker_open=True, breaker_reason=reason)


def is_expired(mandate: Mandate, now: datetime) -> bool:
    return now >= parse_ts(mandate.expires_at, strict=True)


# --- spend and the gate -------------------------------------------------------------

@dataclass(frozen=True)
class SpendWindows:
    day_usd: float = 0.0
    week_usd: float = 0.0


EVENT_COST_KINDS = ("judge-cost", "overrun-charge", "nested-spawn-cost")


def _under(path: str, directory: str) -> bool:
    prefix = posixpath.normpath(directory).rstrip("/") + "/"
    return posixpath.normpath(path).startswith(prefix)


def priced(amount) -> bool:
    """Only finite non-negative charges can enter an item or a rolling window."""
    try:
        return type(amount) in (int, float) and 0 <= float(amount) < float("inf")
    except OverflowError:
        return False


def _spend_amounts(
    cost_rows: Iterable[Mapping],
    events: Iterable[Mapping],
    mandate_dir: str,
) -> "list[tuple[object, float]]":
    amounts: "list[tuple[object, float]]" = []
    for row in cost_rows:
        if row.get("event") == "refused":
            continue
        plan_path = row.get("plan_path")
        cost = row.get("cost_usd")
        if not isinstance(plan_path, str) or not priced(cost):
            continue
        if _under(plan_path, mandate_dir):
            amounts.append((row.get("ts"), float(cost)))
    for event in events:
        if event.get("event") not in EVENT_COST_KINDS:
            continue
        cost = (event.get("detail") or {}).get("cost_usd")
        if not priced(cost):
            continue
        amounts.append((event.get("ts"), float(cost)))
    return amounts


def item_cost_rows(cost_rows: Iterable[Mapping], item_dir: str) -> "tuple[float, int]":
    """Total cost and row count of the cost rows whose plan path lies under one item directory."""
    total, count = 0.0, 0
    for row in cost_rows:
        if row.get("event") == "refused":
            continue
        plan_path, cost = row.get("plan_path"), row.get("cost_usd")
        if not isinstance(plan_path, str) or not priced(cost):
            continue
        if _under(plan_path, item_dir):
            total, count = total + float(cost), count + 1
    return total, count


def compute_spend(
    cost_rows: Iterable[Mapping],
    events: Iterable[Mapping],
    mandate_dir: str,
    now: datetime,
) -> SpendWindows:
    """Spend over the rolling 24 h and 7 x 24 h windows ending at `now`.

    Cost rows count only when their plan_path lies under `mandate_dir`; judge-cost and
    overrun-charge events count wherever they are. A row whose timestamp cannot be read
    counts in both windows -- an unreadable record must not shrink a spend cap.
    """
    day_start = now - timedelta(hours=DAY_HOURS)
    week_start = now - timedelta(hours=WEEK_HOURS)
    day = week = 0.0
    for ts, amount in _spend_amounts(cost_rows, events, mandate_dir):
        moment = parse_ts(ts)
        if moment is None or moment > day_start:
            day += amount
        if moment is None or moment > week_start:
            week += amount
    return SpendWindows(day_usd=day, week_usd=week)


def remaining_budgets(mandate: Mandate, spend: SpendWindows, item_usd: float | None = None) -> dict[str, float]:
    """Unspent amounts before a paid call. Triage has no current item."""
    remaining = {
        "daily-budget": mandate.daily_usd - spend.day_usd,
        "weekly-budget": mandate.weekly_usd - spend.week_usd,
    }
    if item_usd is not None:
        remaining["item-usd-cap"] = mandate.item_usd_cap - item_usd
    return remaining


@dataclass(frozen=True)
class GateResult:
    may_start: bool
    reasons: "tuple[str, ...]" = ()


def gate(
    mandate: "Mandate | None",
    now: datetime,
    spend: SpendWindows,
    cycle_elapsed_minutes: float = 0.0,
) -> GateResult:
    """May a cycle (or the next step of one) start? Every refusal reason is reported."""
    if mandate is None:
        return GateResult(False, ("no-mandate",))
    reasons = []
    if is_expired(mandate, now):
        reasons.append("expired")
    if mandate.paused:
        reasons.append("paused")
    if mandate.breaker_open:
        reasons.append("breaker-open")
    if spend.day_usd >= mandate.daily_usd:
        reasons.append("daily-budget")
    if spend.week_usd >= mandate.weekly_usd:
        reasons.append("weekly-budget")
    if cycle_elapsed_minutes >= mandate.cycle_minutes_cap:
        reasons.append("cycle-minutes-cap")
    return GateResult(not reasons, tuple(reasons))


# --- refused-start notice ------------------------------------------------------------

def refusal_notice_due(reasons: Iterable[str], events: Iterable[Mapping], now: datetime) -> bool:
    """False once a delivered notice for this reason set went out on the same UTC date."""
    wanted = sorted(reasons)
    for event in events:
        if event.get("event") != REFUSED_NOTICE_EVENT:
            continue
        sent = parse_ts(event.get("ts"))
        detail = event.get("detail") or {}
        if (
            sent is not None
            and sent.date() == now.date()
            and sorted(detail.get("reasons") or ()) == wanted
            and digest_counts_as_delivered(detail)
        ):
            return False
    return True


def cycle_activity(cycle_rows: Sequence[Mapping]) -> dict:
    """Count complete starts in the folded records, independent of notice retries."""
    refused = 0
    for row in reversed(cycle_rows):
        if row.get("status") != "refused":
            break
        refused += 1
    last = next((r.get("ended_at") for r in reversed(cycle_rows) if r.get("taken")), None)
    return {"consecutive_refusals": refused, "last_item_cycle_end": last}


def blocked_since(
    cycle_rows: Sequence[Mapping], events: Iterable[Mapping], reasons: Iterable[str],
) -> "datetime | None":
    """Earliest of the trailing refused run's start and, for breaker-open, the last trip."""
    candidates = []
    run_start = None
    for row in reversed(cycle_rows):
        if row.get("status") != "refused":
            break
        run_start = parse_ts(row.get("started_at")) or run_start
    if run_start is not None:
        candidates.append(run_start)
    if "breaker-open" in reasons:
        trips = [t for t in (parse_ts(e.get("ts")) for e in events if e.get("event") == "breaker-open") if t]
        if trips:
            candidates.append(max(trips))
    return min(candidates) if candidates else None


def spend_clears_at(
    cost_rows: Iterable[Mapping], events: Iterable[Mapping], mandate_dir: str,
    now: datetime, window_hours: float, cap_usd: float,
) -> "datetime | None":
    """When the rolling window's spend falls under `cap_usd` if nothing more is spent."""
    amounts = _spend_amounts(cost_rows, events, mandate_dir)
    start = now - timedelta(hours=window_hours)
    inside = sorted(
        (m, a) for m, a in ((parse_ts(ts), a) for ts, a in amounts) if m is not None and m > start
    )
    total = sum(a for _, a in inside) + sum(a for ts, a in amounts if parse_ts(ts) is None)
    for moment, amount in inside:
        total -= amount
        if total < cap_usd:
            return moment + timedelta(hours=window_hours)
    return None


def unblock_commands(
    reasons: Iterable[str],
    mandate: "Mandate | None",
    now: datetime,
    clears_at: "Mapping[str, datetime] | None" = None,
) -> "list[str]":
    """One line per reason that someone can act on; budget reasons only say when they lift."""
    clears_at = clears_at or {}
    lines = []
    for reason in reasons:
        if reason in ("breaker-open", "paused"):
            lines.append(f"{reason}: agentctl mandate-resume --by <you>")
        elif reason == "expired":
            lines.append(f"{reason}: agentctl mandate-extend --days <n> --by <you>")
        elif reason in ("daily-budget", "weekly-budget"):
            moment = clears_at.get(reason)
            when = f"at {format_ts(moment)}" if moment else "when the spend window rolls over"
            lines.append(f"{reason}: clears by itself {when}")
        elif reason == "no-mandate":
            lines.append(f"{reason}: agentctl mandate-grant ... --by <you>")
    return lines


# --- issues: normalization, open-PR references, eligibility, triage, selection ---------

def normalize_issue(raw: Mapping) -> dict:
    """`gh issue list --json number,labels,author,createdAt` row -> {number, labels, author, created_at}."""
    labels = [(item.get("name") if isinstance(item, Mapping) else item) for item in raw.get("labels") or []]
    author = raw.get("author")
    login = author.get("login") if isinstance(author, Mapping) else author
    return {
        "number": int(raw["number"]),
        "labels": [str(name) for name in labels if name],
        "author": str(login or ""),
        "created_at": raw.get("createdAt") or raw.get("created_at") or "",
    }


_ISSUE_TOKEN = re.compile(r"(?<!\w)#(\d+)(?!\w)")
_MANDATE_BRANCH = re.compile(r"^mandate/(\d+)-")


def pr_referenced_issues(prs: Iterable[Mapping]) -> "set[int]":
    """Issue numbers some open PR references: `#n` as a token in title or body, or a
    head branch `mandate/<n>-*`."""
    referenced: "set[int]" = set()
    for pr in prs:
        for text in (pr.get("title"), pr.get("body")):
            referenced.update(int(m) for m in _ISSUE_TOKEN.findall(text or ""))
        branch = _MANDATE_BRANCH.match(pr.get("headRefName") or "")
        if branch:
            referenced.add(int(branch.group(1)))
    return referenced


@dataclass(frozen=True)
class Candidate:
    issue: int
    labels: "tuple[str, ...]"
    eligible: bool
    reason: str
    auto_ok_source: "str | None" = None
    created_at: str = ""


def _in_domain(labels: Sequence[str]) -> bool:
    return any(name in DOMAIN_LABELS for name in labels)


def _latest_cycle_label_row(label_rows: Iterable[Mapping], issue: int, label: str) -> "Mapping | None":
    latest = None
    latest_ts = None
    for row in label_rows:
        if row.get("issue") != issue or row.get("label") != label or row.get("by") != "cycle":
            continue
        moment = parse_ts(row.get("ts"))
        if latest is None or (moment is not None and (latest_ts is None or moment >= latest_ts)):
            latest, latest_ts = row, moment
    return latest


def digest_counts_as_delivered(delivery) -> bool:
    """Did this delivery record reach a real notifier -- the file copy nobody reads does not count."""
    if not isinstance(delivery, Mapping):
        return False
    return (
        delivery.get("ok") is True
        and delivery.get("notifier") not in (None, "", "file")
        and parse_ts(delivery.get("delivered_at")) is not None
    )


def evaluate_candidate(
    issue: Mapping,
    *,
    owner: str,
    labels_cfg: Mapping[str, str],
    label_rows: Sequence[Mapping],
    digests: Mapping[str, Mapping],
    pr_refs: "set[int]",
    veto_window_hours: float,
    now: datetime,
    failed_issues: "frozenset[int]" = frozenset(),
) -> Candidate:
    """May this issue be taken in this cycle, and if not, why not.

    `issue` is the normalized shape of `normalize_issue`. `label_rows` is the cycle's own
    label log: the repo owner's account applies every label, so only that log can tell a
    label the user set from one the cycle set. `digests` maps cycle_id to the delivery
    record of that cycle's digest.
    """
    number = issue["number"]
    names = tuple(issue.get("labels") or ())
    created_at = issue.get("created_at") or ""

    def result(eligible: bool, reason: str, source: "str | None" = None) -> Candidate:
        return Candidate(number, names, eligible, reason, source, created_at)

    ok, no, veto = labels_cfg["ok"], labels_cfg["no"], labels_cfg["veto"]
    if issue.get("author") != owner:
        return result(False, "not-owner-authored")
    if not _in_domain(names):
        return result(False, "out-of-domain")
    if veto in names:
        return result(False, "vetoed")
    if UMBRELLA_LABEL in names:
        return result(False, "process-umbrella")
    if number in pr_refs:
        return result(False, "open-pr")
    if number in failed_issues:
        return result(False, "failed-before")
    if no in names:
        return result(False, "auto-no")
    if ok not in names:
        return result(False, "not-auto-ok")
    applied = _latest_cycle_label_row(label_rows, number, ok)
    if applied is None:
        return result(True, "user-set", "user")
    if SEVERITY_HIGH_LABEL in names:
        return result(False, "severity-high-cycle-set", "cycle")
    delivery = digests.get(str(applied.get("cycle_id")))
    if not digest_counts_as_delivered(delivery):
        return result(False, "digest-not-delivered", "cycle")
    delivered_at = parse_ts(delivery["delivered_at"])
    if now < delivered_at + timedelta(hours=veto_window_hours):
        return result(False, "veto-window", "cycle")
    return result(True, "cycle-set-veto-window-passed", "cycle")


def _age_key(item) -> "tuple[str, int]":
    created, number = (
        (item.created_at, item.issue) if isinstance(item, Candidate)
        else (item.get("created_at") or "", item["number"])
    )
    moment = parse_ts(created)
    return (format_ts(moment) if moment else "", number)


def triage_candidates(
    issues: Iterable[Mapping], *, owner: str, labels_cfg: Mapping[str, str],
) -> "list[dict]":
    """Issues the triage judge may see, oldest first: owner-authored, in the domain, and
    carrying none of auto-ok, auto-no, no-auto, severity:high, process-umbrella."""
    barred = {labels_cfg["ok"], labels_cfg["no"], labels_cfg["veto"], SEVERITY_HIGH_LABEL, UMBRELLA_LABEL}
    seen = [
        issue for issue in issues
        if issue.get("author") == owner
        and _in_domain(issue.get("labels") or ())
        and not barred.intersection(issue.get("labels") or ())
    ]
    return sorted(seen, key=_age_key)


def select_take(
    candidates: Iterable[Candidate], *, max_items: int, rank: "Sequence[int] | None" = None,
) -> "list[int]":
    """Eligible candidates in taking order, cut to `max_items`: the board rank when one is
    given (unranked ones after, oldest first), else oldest first."""
    eligible = sorted((c for c in candidates if c.eligible), key=_age_key)
    if rank:
        position = {number: index for index, number in enumerate(rank)}
        eligible.sort(key=lambda c: position.get(c.issue, len(position)))
    return [c.issue for c in eligible[: max(0, int(max_items))]]


# --- the test gate, overrun, outcome -------------------------------------------------

def failing_ids(baseline_passed: Iterable[str], item_passed: Iterable[str]) -> "list[str]":
    """Test ids that passed on the baseline and did not pass on the item (a vanished
    test or a collection error is a failure of its ids)."""
    return sorted(set(baseline_passed) - set(item_passed))


def passes(baseline_passed: Iterable[str], item_passed: Iterable[str]) -> bool:
    return not failing_ids(baseline_passed, item_passed)


def test_module_of(test_id: str, groups: "Sequence[Iterable[str]]") -> "int | None":
    """Index of the group holding the `.py` path whose dotted form is, or is a dotted prefix of,
    the module part of `test_id`; None when no group holds one. Pure: the filesystem is never read.

    The module part is what precedes `::`; a collection error has an empty classname, so its
    id is `::<dotted module>` and the module part is what follows.

    Assumes junit classnames mirror repo paths (`scripts/tests/test_x.py` -> `scripts.tests.test_x`),
    which holds for the suite run from the repo root."""
    head, _, tail = test_id.partition("::")
    module = head or tail
    for index, group in enumerate(groups):
        for path in group:
            if not path.endswith(".py"):
                continue
            dotted = path[:-3].replace("/", ".")
            if module == dotted or module.startswith(dotted + "."):
                return index
    return None


def split_failures(
    baseline_passed: Iterable[str], baseline_seen: Iterable[str],
    item_passed: Iterable[str], item_seen: Iterable[str],
    groups: "Sequence[Iterable[str]]",
) -> "tuple[list[str], list[str]]":
    """`failing_ids` split into (failing, excused), both sorted.

    An id is excused when the item run never saw it (the item removed or renamed the test),
    it maps to a module group of the item's diff (`groups`: the paths of one name-status line,
    so a rename holds both sides), and nothing in that whole group is a new failure -- an id
    not passing on the item that was not already not passing on the baseline."""
    item_seen = set(item_seen)
    new_bad = (item_seen - set(item_passed)) - (set(baseline_seen) - set(baseline_passed))
    groups = [list(group) for group in groups]
    dirty = {index for index in (test_module_of(ident, groups) for ident in new_bad) if index is not None}
    failing, excused = [], []
    for ident in failing_ids(baseline_passed, item_passed):
        index = test_module_of(ident, groups)
        if ident in item_seen or index is None or index in dirty:
            failing.append(ident)
        else:
            excused.append(ident)
    return failing, excused


def passes_after_rerun(
    baseline_passed: Iterable[str], item_passed: Iterable[str], rerun_passed: Iterable[str],
    excused: Iterable[str] = (),
) -> bool:
    """The item verdict once the ids that failed the first run have been rerun once; an id
    `split_failures` excused is not held against the item, as it was not on the first run."""
    return passes(set(baseline_passed) - set(excused), set(item_passed) | set(rerun_passed))


WORKTREE_TOKEN = "<worktree>"


def canonical_test_id(ident: str, worktree_roots: Iterable[str]) -> str:
    """A junit id with every spelling of its run's worktree path replaced by one token, so a
    parametrized id that embeds that path names the same test on the baseline and on the item
    (the two runs live in different worktrees, and a symlinked temp root gives one worktree two
    spellings)."""
    roots = sorted({root.rstrip("/") for root in worktree_roots if root}, key=len, reverse=True)
    for root in roots:
        ident = ident.replace(root, WORKTREE_TOKEN)
    return ident


@dataclass(frozen=True)
class OverrunVerdict:
    overrun: bool
    reasons: "tuple[str, ...]" = ()


def check_overrun(
    item_usd: float, elapsed_minutes: float, *, usd_cap: float, minutes_cap: float,
) -> OverrunVerdict:
    reasons = []
    if item_usd > usd_cap:
        reasons.append("item-usd-cap")
    if elapsed_minutes > minutes_cap:
        reasons.append("item-minutes-cap")
    return OverrunVerdict(bool(reasons), tuple(reasons))


def killed_spawn_charge(has_cost_row: bool, usd_cap: float, transcript_usd: "float | None" = None) -> float:
    """What a killed spawn costs the spend windows: its cost row if it left one (counted
    already), else the usage its transcript shows, else the whole per-item cap."""
    if has_cost_row:
        return 0.0
    if transcript_usd is not None:
        return max(0.0, float(transcript_usd))
    return float(usd_cap)


def opens_breaker(outcome: str, failure_kind: str = "") -> bool:
    """A failed item opens the breaker unless its kind is item-local: one issue's own
    failure says nothing about the cycle. An unknown outcome or kind opens it (fail-safe)."""
    if outcome in ("pr-opened", "overrun", "declined", "limit"):
        return False
    return outcome != "failed" or failure_kind not in ITEM_FAILURE_KINDS


def _ordered_rows(item_rows: Iterable[Mapping]) -> "list[Mapping]":
    """Rows oldest first: by timestamp, file order breaking ties; unparsable timestamps first."""
    floor = datetime.min.replace(tzinfo=timezone.utc)
    keyed = [(parse_ts(row.get("ts")) or floor, index, row) for index, row in enumerate(item_rows)]
    return [row for _, _, row in sorted(keyed, key=lambda entry: entry[:2])]


def _is_item_local_failure(row: Mapping) -> bool:
    return row.get("outcome") == "failed" and row.get("failure_kind") in ITEM_FAILURE_KINDS


def local_failure_run(item_rows: Iterable[Mapping], since_ts) -> "list[int]":
    """Issues of the trailing run of item-local failures among the rows stamped at or after
    `since_ts`. A pr-opened row (or any failure that is not item-local) ends the run;
    declined, overrun and limit rows are neither a success nor a failure and are skipped."""
    since = parse_ts(since_ts, strict=True)
    run: "list[int]" = []
    for row in _ordered_rows(item_rows):
        moment = parse_ts(row.get("ts"))
        if moment is None or moment < since:
            continue
        if _is_item_local_failure(row):
            run.append(int(row["issue"]))
        elif row.get("outcome") not in ("declined", "overrun", "limit"):
            run = []
    return run


def local_failure_streak(item_rows: Iterable[Mapping], since_ts) -> int:
    return len(local_failure_run(item_rows, since_ts))


def failed_issues(item_rows: Iterable[Mapping], events: Iterable[Mapping]) -> "frozenset[int]":
    return frozenset(failed_attempts(item_rows, events))


def failed_attempts(item_rows: Iterable[Mapping], events: Iterable[Mapping]) -> "dict[int, Mapping]":
    """Per issue, the failing row of an issue whose latest attempt (a failed or pr-opened
    row) failed item-locally and that the user has not allowed again since: declined,
    overrun and limit rows are not attempts, so a later one never lifts a failure."""
    latest: "dict[int, Mapping]" = {}
    for row in _ordered_rows(item_rows):
        if row.get("outcome") in ("failed", "pr-opened"):
            latest[int(row["issue"])] = row
    allowed: "dict[int, datetime]" = {}
    for event in events:
        if event.get("event") != RETRY_ALLOWED_EVENT:
            continue
        moment = parse_ts(event.get("ts"))
        try:
            issue = int((event.get("detail") or {}).get("issue"))
        except (TypeError, ValueError):
            continue
        if moment is not None and (issue not in allowed or moment > allowed[issue]):
            allowed[issue] = moment
    floor = datetime.min.replace(tzinfo=timezone.utc)
    return {
        issue: row for issue, row in latest.items()
        if _is_item_local_failure(row) and allowed.get(issue, floor) <= (parse_ts(row.get("ts")) or floor)
    }


# --- the ask points of a linked child ----------------------------------------------------

ASK_SETTLED = "settled"
ASK_EXCEEDS = "exceeds"
ASK_KINDS = (
    "child-self-approval", "child-plan-outside-norm", "check-failed", "over-bound-inline",
    "review-reject", "permission-covered", "permission-outside", "effort-fire-spend",
    "effort-fire-wall-clock", "effort-fire-replans", "since-user-backstop", "replan-ceiling",
    "review-backstop", "question-for-user", "norm-mismatch", "incomplete", "user-only-verb",
    "loop-detected", "landing", "resolution", "acceptance", "account-limit", "contour-incomplete",
)


@dataclass(frozen=True)
class AskVerdict:
    kind: str
    cls: str
    answer: str = ""
    reason: str = ""


def classify_ask(kind, observed, mandate, *, rounds, rounds_limit) -> AskVerdict:
    """Does the mandate settle this engine ask, or does it exceed the mandate?

    `kind` selects the branch; the class comes only from the observed keys the branch reads
    and from `rounds < rounds_limit`. A key that is missing, wrongly typed or contradicts the
    kind gives `observation:<key>`, and an unknown kind is `unclassified`: stop, never go on.
    """
    under_limit = rounds < rounds_limit
    absent = object()

    def get(key, *types):
        value = observed.get(key, absent) if isinstance(observed, Mapping) else absent
        if type(value) is bool and bool not in types:
            return absent
        return value if isinstance(value, types) else absent

    def settled(answer):
        return AskVerdict(kind, ASK_SETTLED, answer=answer)

    def exceeds(reason):
        return AskVerdict(kind, ASK_EXCEEDS, reason=reason)

    if kind not in ASK_KINDS:
        return exceeds("unclassified")
    if kind == "child-self-approval":
        basis, codes = get("child_basis", str, type(None)), get("norm_reasons", list)
        if basis is absent:
            return exceeds("observation:child_basis")
        if codes is absent:
            return exceeds("observation:norm_reasons")
        if codes:
            return exceeds("plan-outside-mandate:" + ",".join(str(code) for code in codes))
        if basis != "parent_norm":
            return exceeds("observation:child_basis")
        return settled("parent-norm")
    if kind == "child-plan-outside-norm":
        codes = get("norm_reasons", list)
        if codes is absent:
            return exceeds("observation:norm_reasons")
        return exceeds("plan-outside-mandate:" + ",".join(str(code) for code in codes))
    if kind == "check-failed":
        if get("check_green", bool) is not False:
            return exceeds("observation:check_green")
        return settled("reject") if under_limit else exceeds("rounds")
    if kind == "over-bound-inline":
        over_bound, basis = get("over_bound", bool), get("child_basis", str, type(None))
        if over_bound is not True:
            return exceeds("observation:over_bound")
        if basis is absent or basis == "parent_norm":
            return exceeds("observation:child_basis")
        return settled("reject") if under_limit else exceeds("rounds")
    if kind == "review-reject":
        if get("review_verdict", str) != "reject":
            return exceeds("observation:review_verdict")
        return settled("reject") if under_limit else exceeds("rounds")
    if kind == "permission-covered":
        covered, denials = get("covered", bool), get("covered_denials", int)
        if covered is absent:
            return exceeds("observation:covered")
        if denials is absent or denials < 0:
            return exceeds("observation:covered_denials")
        if not covered:
            return exceeds("permission-outside-mandate")
        if denials >= 1:
            return exceeds("materialization-defect")
        return settled("resume") if under_limit else exceeds("rounds")
    if kind == "contour-incomplete":
        node = get("child_node", str)
        if node is absent or node == "RESOLUTION":
            return exceeds("observation:child_node")
        return settled("resume")
    if kind == "permission-outside":
        return exceeds("permission-outside-mandate")
    if kind == "effort-fire-spend":
        return exceeds("effort-spend" if get("fire_scale", str) == "spend" else "observation:fire_scale")
    if kind == "effort-fire-wall-clock":
        return exceeds("effort-wall-clock" if get("fire_scale", str) == "wall-clock" else "observation:fire_scale")
    if kind == "effort-fire-replans":
        return exceeds("effort-replans" if get("fire_scale", str) == "replans" else "observation:fire_scale")
    if kind == "since-user-backstop":
        return exceeds("backstop")
    if kind == "replan-ceiling":
        return exceeds("replan-ceiling")
    if kind == "review-backstop":
        return exceeds("review-rounds")
    if kind == "question-for-user":
        return exceeds("question-for-user" if get("fire_scale", str, type(None)) is None else "observation:fire_scale")
    if kind == "norm-mismatch":
        return exceeds("norm-mismatch")
    if kind == "incomplete":
        return exceeds("incomplete" if get("fire_scale", str, type(None)) is None else "observation:fire_scale")
    if kind == "user-only-verb":
        verb = get("user_verb", str)
        return exceeds("observation:user_verb" if verb is absent else "needs-user:" + verb)
    if kind == "loop-detected":
        return exceeds("loop-detected")
    if kind == "landing":
        return settled("landing-waiver") if get("landing_waiver", bool) is True else exceeds("observation:landing_waiver")
    if kind == "resolution":
        return settled("no-resolve") if get("child_node", str) == "RESOLUTION" else exceeds("observation:child_node")
    if kind == "acceptance":
        return settled("inactive") if get("acceptance_active", bool) is False else exceeds("observation:acceptance_active")
    return exceeds("account-limit" if get("account_limited", bool) is True else "observation:account_limited")


ACCOUNT_LIMIT_REASON = "account-limit"
ACCOUNT_LIMIT_ERROR = "rate_limit"
ACCOUNT_LIMIT_STATUS = 429


def stop_disposition(verdict: AskVerdict) -> "tuple[str, object]":
    """Map an exceeds verdict onto today's outcomes: resource stops are overrun (retried by the
    ordinary rules), the account limit is limit, and every authority stop is declined. None of
    them opens the breaker or grows the failure streak."""
    if verdict.cls != ASK_EXCEEDS:
        raise ValueError(f"a {verdict.cls} verdict has no stop disposition")
    reason = verdict.reason
    if reason in ("effort-spend", "effort-wall-clock"):
        return "overrun", [reason]
    if reason == ACCOUNT_LIMIT_REASON:
        return "limit", [ACCOUNT_LIMIT_REASON]
    return "declined", "exceeds-mandate"


def account_limited(marker, transcript_records: Iterable[Mapping]) -> bool:
    """Did the account's rate limit, not the child's work, end this spawn? Only the last
    assistant record of the transcript speaks, and only when no genuine marker was returned."""
    if marker not in (None, "MALFORMED", "CHILD_INFRA_FAILURE"):
        return False
    last = None
    for record in transcript_records:
        if isinstance(record, Mapping) and record.get("type") == "assistant":
            last = record
    if last is None:
        return False
    if last.get("isApiErrorMessage") is not True:
        return False
    return last.get("error") == ACCOUNT_LIMIT_ERROR or last.get("apiErrorStatus") == ACCOUNT_LIMIT_STATUS


# --- the item norm and its approval -----------------------------------------------------

MANDATE_BASIS = "mandate"


def mandate_approver(mandate_id: str) -> str:
    return f"{MANDATE_BASIS}:{mandate_id}"


ITEM_PLACE = "mandate_cycle"  # a member of lib/telemetry/tables/places.toml; this module reads no file


CHECK_ITEM_FACTS = (
    "check-item takes about an hour: it runs the constitution check, org-neutral, the full suite against "
    "the cycle baseline, the gate scripts and the size bound. While developing run targeted pytest only; "
    "run check-item once, at the end, with exactly the command line the stage gives (no extra flags), and "
    "once more after a red."
)


def small_path_text(bound) -> str:
    return (
        f"A change within {bound} lines needs no plan. Through the channel run `classify --changed-lines <n>`, "
        "`next-stage`, edit, `record-result --status passed`, then `verify-final`; return COMPLETED only once "
        "your session is at RESOLUTION."
    )


def item_norm_toml(*, mandate, issue, title, body, cycle_id, base_sha, bound, worktree, repo, item_dir,
                   place: str = ITEM_PLACE) -> str:
    """The deterministic one-stage norm a cycle item runs under. The issue title and body are
    data: cut, then written as TOML basic strings, so no text of theirs can open a table."""

    def q(text) -> str:
        out = ['"']
        for ch in str(text):
            if ch == "\\":
                out.append("\\\\")
            elif ch == '"':
                out.append('\\"')
            elif ch == "\n":
                out.append("\\n")
            elif ord(ch) < 0x20 or ord(ch) == 0x7F:
                out.append("\\u%04x" % ord(ch))
            else:
                out.append(ch)
        out.append('"')
        return "".join(out)

    def field(key, value) -> str:
        return f"{key} = {q(value)}"

    title = str(title)[:200]
    body = str(body)
    if len(body) > 2000:
        body = body[:2000] + f"\n(cut; full text: issue #{issue})"
    check = f"python3 {repo}/scripts/mandate-cycle.py check-item --item-dir {item_dir}"
    control = f"{check} --head {base_sha}"
    thinker = f"Bash(python3 {repo}/scripts/spawn-specialist.py --kind thinker:*)"
    lines = [
        "[meta]",
        f"task_id = {q(f'mandate-{cycle_id}-{issue}')}",
        'weight_class = "substantive"',
        f"repo_root = {q(worktree)}",
        field("goal", f"(I1) Core issue #{issue} is resolved in the item worktree {worktree}, and the cycle's check-item passes on it, ready for the pull request the cycle opens."),
        field("done_criterion", f"(I1) check-item for issue #{issue} of cycle {cycle_id} exits 0 on the item worktree's uncommitted tree."),
        field("external_research", "Not warranted for the norm: the issue body states the defect and the repository holds the fix. The child's own plan decides its own research."),
        field("landing_waiver", "delivered as a pull request opened by the cycle; a person reviews and lands it"),
        "",
        "[meta.order]",
        field("customer_id", mandate_approver(mandate.id)),
        field("customer", f"The standing mandate {mandate.id}, granted by the user (ADR-0008). Cycle {cycle_id} took Core issue #{issue} from the mandate's debt queue."),
        field("functional_place", f"Core issue #{issue}: {title}. The issue body states what is wrong now:\n{body}"),
        field("place", place),
        "requires_traceability = true",
        "",
        "[[meta.order.requirements]]",
        'id = "I1"',
        field("text", f"Resolve issue #{issue} as its body states, inside the item worktree, so that check-item passes: constitution, org-neutral, the full suite with no regression against the cycle baseline, the gate scripts, and the bound rule. Delivery is a pull request opened by the cycle."),
        field("derivation", f"The mandate's triage selected #{issue}; check-item is the cycle's acceptance."),
        "",
        "[meta.order.coverage]",
        'I1 = ["stage 1 verify_command"]',
        "",
        "[[final_check]]",
        'label = "item check"',
        field("command", check),
        "expected_exit = 0",
        "",
        "[[stage]]",
        "index = 1",
        "depends_on = []",
        field("title", f"Resolve issue #{issue} in the item worktree"),
        'executor = "spawn:developer"',
        'criterion_type = "measurable"',
        field("verify_command", check),
        field("negative_control", control),
        "expected_negative_exit = 1",
        field("expected_result_image", f"(I1) The item worktree's uncommitted tree resolves issue #{issue} as its body states, check-item exits 0 on it, and nothing is committed."),
        'done_criterion = "(I1) The verify_command exits 0 and the negative_control exits 1."',
        field("material", f"(I1) The item worktree {worktree} at base {base_sha}: the files issue #{issue} concerns."),
        'material_refs = ["."]',
        field("knowledge", f"(I1) Issue #{issue}: {title}\n{body}\nThe repository's own instructions and tests. {CHECK_ITEM_FACTS}"),
        'knowledge_refs = ["."]',
        'means = "(I1) The repository\'s code, tests and tools inside the worktree; pytest; a thinker review through the granted spawn command."',
        field("method", f"(I1) Change only what the issue requires, only inside the worktree, and leave the change uncommitted: the cycle commits after its own check. A change over {bound} production lines is made under the child's own plan, approved on the parent norm, whose final check is this stage's verify_command."),
        field("procedure", f"1. Read the issue and the code it names. 2. Classify the change; write a plan when it is over {bound} lines. {small_path_text(bound)} 3. Edit and test inside the worktree with targeted pytest. 4. Run the item check once, at the end, with exactly the command line of this stage; after a red, fix and run it once more. 5. Return COMPLETED."),
        field("preconditions", f"(I1) The cycle created the worktree at {base_sha} and stored the suite baseline of cycle {cycle_id}."),
        field("conditions", f"(I1) The item's history includes the cycle's baseline revision. [probe: git merge-base HEAD {base_sha} => {base_sha}]"),
        field("invariants", f"(I1) Work only inside {worktree}. No commit, no push, no git grant. The mandate's caps bound spend and time. Files outside the worktree stay unchanged. The suite shows no regression against the cycle baseline. Repo text stays English-only."),
        'capability_required = "(I1) Development in this repository\'s languages and test framework."',
        "",
        "[stage.grants]",
        f'allow = ["Bash(python3 -m pytest:*)", {q(thinker)}]',
        f'add_dirs = [{{ path = {q(worktree)}, mode = "write" }}]',
        "",
        "[stage.principle]",
        'statement = "(I1) A debt issue is resolved when the repository\'s acceptance checks pass on the change, judged by a checker the resolver cannot edit."',
        'source = "regularity:a-controls-defects-surface-only-when-it-is-executed"',
        'derivation = "The mandate\'s acceptance rule (check-item, docs/operations/background-mandate.md § One cycle; ADR-0008): check-item runs the live repo\'s checker by absolute path against the worktree\'s tree, so a green verdict is not the resolver\'s own claim, and the issue body names what must change; the two together fix the result."',
        'confidence = "medium"',
        'refutation = "An item whose check-item is green while a person reviewing the pull request finds the issue not resolved."',
        "",
    ]
    return "\n".join(lines)


def mandate_approval_problems(plan_text, inputs, mandate, gate_result) -> "list[str]":
    """Why the mandate may not approve this plan, empty when it may: its gate admits a start and
    the plan is byte-for-byte the norm re-rendered from the recorded inputs. Never raises."""
    problems = []
    if not getattr(gate_result, "may_start", False):
        problems.append("gate: " + ",".join(getattr(gate_result, "reasons", ())))
    return problems + item_norm_render_problems(plan_text, inputs, mandate)


def item_norm_render_problems(plan_text, inputs, mandate) -> "list[str]":
    """Why `plan_text` is not byte-for-byte the item norm re-rendered from `inputs` for `mandate`,
    empty when it is. The one comparison the mandate's approval and the grounding exemption share."""
    if not isinstance(inputs, Mapping):
        return ["inputs: not an object"]
    problems = []
    rest = dict(inputs)
    if rest.pop("mandate_id", None) != mandate.id:
        problems.append("inputs: mandate_id does not name this mandate")
    try:
        rendered = item_norm_toml(**rest, mandate=mandate)
    except (TypeError, ValueError, AttributeError, KeyError) as error:
        return problems + [f"inputs: cannot render the item norm ({type(error).__name__})"]
    if plan_text != rendered:
        problems.append("plan: not the item norm rendered from the recorded inputs")
    return problems


# --- the constitution classifier ------------------------------------------------------

@dataclass(frozen=True)
class ConstitutionVerdict:
    reject: bool
    offending: "tuple[tuple[str, str], ...]" = ()


_OCTAL = re.compile(r"\\([0-7]{3})")
_SIMPLE_ESCAPES = {"\\\\": "\\", '\\"': '"', "\\t": "\t", "\\n": "\n"}


def _unquote(path: str) -> str:
    """Undo git's C-style quoting of a path that has unusual characters."""
    if not (len(path) >= 2 and path.startswith('"') and path.endswith('"')):
        return path
    body = path[1:-1]
    raw = bytearray()
    index = 0
    while index < len(body):
        chunk = body[index:index + 4]
        if _OCTAL.match(chunk):
            raw.append(int(chunk[1:4], 8))
            index += 4
        elif body[index:index + 2] in _SIMPLE_ESCAPES:
            raw.extend(_SIMPLE_ESCAPES[body[index:index + 2]].encode("utf-8"))
            index += 2
        else:
            raw.extend(body[index].encode("utf-8"))
            index += 1
    return raw.decode("utf-8", errors="replace")


def _diff_paths(line: str) -> "list[str]":
    """Every path a `git diff --name-status` line names: both sides of a rename or copy.

    git separates the status from the paths with tabs. A line without one is not in that
    shape, so rather than guess which field is the path, the whole line and each
    whitespace-separated token are checked -- over-matching only rejects more.
    """
    fields_ = line.rstrip("\r\n").split("\t")
    if len(fields_) >= 2:
        return [_unquote(p) for p in fields_[1:] if p]
    text = line.strip()
    if not text:
        return []
    return [_unquote(text)] + [_unquote(token) for token in text.split() if token != text]


def diff_path_groups(lines: Iterable[str]) -> "list[list[str]]":
    """One group of paths per `git diff --name-status` line (a rename holds both sides)."""
    return [_diff_paths(line) for line in lines]


def _normal(path: str) -> str:
    return posixpath.normpath(path.replace("\\", "/")).lstrip("/").casefold()


def _entry_matches(path: str, entry: str) -> bool:
    pattern = entry.casefold()
    if pattern.endswith("/"):
        return path.startswith(pattern)
    if any(ch in pattern for ch in "*?["):
        return fnmatch.fnmatchcase(path, pattern)
    return path == pattern or path.startswith(pattern + "/")


def classify_diff(name_status_lines: Iterable[str], constitution: Iterable[str]) -> ConstitutionVerdict:
    """Reject a diff that touches a constitution path on either side of a rename or copy,
    or any file named settings*.json or .gitattributes, or one of FIXED_CONSTITUTION. These fixed
    rules are not part of the removable list."""
    entries = list(constitution)
    offending: "list[tuple[str, str]]" = []
    for line in name_status_lines:
        for raw in _diff_paths(line):
            path = _normal(raw)
            if not path or path == ".":
                continue
            hit = next((e for e in entries if _entry_matches(path, e)), None)
            if hit is None and fnmatch.fnmatchcase(posixpath.basename(path), SETTINGS_GLOB):
                hit = SETTINGS_GLOB
            if hit is None and posixpath.basename(path) == ATTRIBUTES_BASENAME:
                hit = ATTRIBUTES_BASENAME
            if hit is None:
                hit = next((e for e in FIXED_CONSTITUTION if path == e), None)
            if hit is not None:
                offending.append((raw, hit))
    return ConstitutionVerdict(bool(offending), tuple(offending))
