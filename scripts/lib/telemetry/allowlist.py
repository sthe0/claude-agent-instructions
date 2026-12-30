"""What a record's values may carry out of it: the versioned allowlist of the text boundary.

Difficulty removed: an export carried every column and every member of an event's payload as
stored, so free prose left the record wherever a writer had put it, and a list of the kinds
whose text is withheld knew only the kinds it listed.

Structured identifiers, measures, categories and links leave a record; free prose stays in it
unless a transfer opts in to text (R9, R11). A value crosses the boundary in a column of a
merged table or in a member of an event's payload, and each is classified here by name, at
PAYLOAD_VERSION: COLUMNS for the columns, EVENT_MEMBERS and ANY_MEMBERS for the members of a
payload. A column, a kind or a member the lists do not name is refused, by an export before it
projects and by a merge before any write, as is a value its class does not admit and a payload
version this Core does not hold. Nothing is dropped quietly: a transfer carries every member a
kind classifies, or it is refused.

A class is a shape, not a vocabulary: a number (finite, no boolean), a flag (true, false, 0 or
1), an identifier (one word of the characters names, times and digests are written with: a
phrase is not one, however short), a path to a transcript, a link to a ledger line, the usage
of a session (JSON text read as JSON: the token counts under the names of the token fields, and
the names of its models) and text. A vocabulary is the closed set of names Core fixes in code
for one position, a weight class or the purpose of a note.

Text is carried only by a transfer that opted in to text; otherwise the transfer carries the
omission marker in its place, and an absent optional value stays absent. The opening of a note's
binding (the salt) is carried by that opt-in only: a default transfer holds none of it, so it
proves nothing and lets nobody test a guess of a withheld note.

A refusal names the table, the column, the kind or the member, and never the value, because the
value is what the boundary keeps.

The lists are held to the record's schema by scripts/tests/test_telemetry_allowlist.py, and to
the product's writers by the guard of scripts/tests/conftest.py. Stdlib and the cause's own
vocabulary only; no SQLite access and no record is opened here.
"""
from __future__ import annotations

import json
import math
import re

from lib.telemetry import cause, emit

PAYLOAD_VERSION = 1
IDENT_LIMIT = 128
PATH_LIMIT = 4096
# The token fields of a session's usage, as lib/opencode_cost.py names them.
TOKEN_FIELDS = frozenset({"input", "output", "reasoning", "cache_read", "cache_write"})
OMITTED_NOTE = cause.OMITTED_NOTE

_IDENT = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.:@/+-]*")
_HEX = re.compile(r"[0-9a-f]+")


class _Class:
    """A class of values: what it admits, its name in a refusal, and whether it holds prose or
    the private opening of a note's binding."""

    def __init__(self, name: str, admits, text: bool = False, opening: bool = False):
        self.name, self.admits, self.text, self.opening = name, admits, text, opening

    def __call__(self, value) -> bool:
        return bool(self.admits(value))


class _Vocabulary(_Class):
    """A closed set of names: the categories Core fixes in code for one position."""

    def __init__(self, name: str, names: frozenset):
        super().__init__(name, lambda value: isinstance(value, str) and value.lower() in names)


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _ident(value) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= IDENT_LIMIT
            and _IDENT.fullmatch(value) is not None)


def _instant(value) -> bool:
    """An instant as the record spells it, or the empty text by which a writer leaves the time
    of an event whose source it could read none of (lib/telemetry/importer.py, _gate_part). The
    row stays in the record, and a later import that reads the time fills the column and the
    member (lib/telemetry/store.py, fill_empty_time)."""
    return value == "" or _ident(value)


def _path(value) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= PATH_LIMIT and value.isprintable()
            and value == value.strip())


def _flag(value) -> bool:
    return isinstance(value, bool) or (type(value) is int and value in (0, 1))


def _text(value) -> bool:
    return isinstance(value, str)


def _hex(value) -> bool:
    return isinstance(value, str) and len(value) % 2 == 0 and _HEX.fullmatch(value) is not None


def _writer_marker(value) -> bool:
    """The stamp of the live emitter on a payload it wrote: the integer 1 (lib/telemetry/emit.py).
    A flag admits true and 1.0 as well; this position does not."""
    return type(value) is int and value == 1


def _link(value) -> bool:
    """A back-reference to a ledger line: the line's path and offset and the digest of the line."""
    if not isinstance(value, dict) or set(value) - {"path", "offset", "sha256"}:
        return False
    path, offset, digest = value.get("path"), value.get("offset"), value.get("sha256")
    return (_path(path) and (offset is None or (type(offset) is int and offset >= 0))
            and (digest is None or _hex(digest)))


class RepeatedName(ValueError):
    """A JSON text names one member of an object twice. A reader that keeps the last name would
    carry a value that the first one held, so the text is read as no JSON here."""


def _object_of(pairs) -> dict:
    names = set()
    for name, _ in pairs:
        if name in names:
            raise RepeatedName(name)
        names.add(name)
    return dict(pairs)


def _no_constant(name: str):
    """A JSON reader admits NaN and the infinities by default; a number a transfer carries is
    finite, so these name no value here."""
    raise ValueError(f"{name} is no JSON value")


def json_value(text: str):
    """The JSON value of `text`, read whole as one reader sees it: an object that names a member
    twice, at any depth, is no JSON here (RepeatedName), and so is text that is no JSON
    (ValueError), NaN and the infinities among it. The one JSON reader of every text a
    transfer may carry."""
    return json.loads(text, object_pairs_hook=_object_of, parse_constant=_no_constant)


def _json_text(value) -> "object | None":
    """The JSON value a column holds as text, or None when the column holds no text that is
    JSON. The text is read as JSON before it is judged, so neither a compact text that happens
    to be one word nor one with spaces is judged as a word, and a text that names one member
    twice is judged by no value of it."""
    if not isinstance(value, str):
        return None
    try:
        return json_value(value)
    except (ValueError, RecursionError):
        return None


def _token_counts(value) -> bool:
    """The token counts of a session: a JSON object that names counts alone, each under the
    name of one token field and a finite number of tokens that is not negative, or null
    where the source says nothing. No other name, no text, nothing nested."""
    counts = _json_text(value)
    return (isinstance(counts, dict) and set(counts) <= TOKEN_FIELDS
            and all(count is None or (_number(count) and count >= 0) for count in counts.values()))


def _model_names(value) -> bool:
    """The names of a session's models: a JSON list of identifiers, each one word."""
    names = _json_text(value)
    return isinstance(names, list) and all(_ident(name) for name in names)


NUMBER = _Class("number", _number)
IDENT = _Class("identifier", _ident)
INSTANT = _Class("instant", _instant)
PATH = _Class("path", _path)
FLAG = _Class("flag", _flag)
TEXT = _Class("text", _text, text=True)
OPENING = _Class("opening", _hex, opening=True)
LINK = _Class("link", _link)
TOKEN_COUNTS = _Class("token counts", _token_counts)
MODEL_NAMES = _Class("model names", _model_names)
PAYLOAD = _Class("payload", lambda value: True)

# The names Core fixes in code for one position: the weight classes of a task (agentctl/state.py,
# WeightClass) and the purpose of the note the acceptance run leaves while it measures a lock
# wait (lib/telemetry/acceptance_modes.py). A name either gains is classified here in the change
# that adds it.
WEIGHT_CLASSES = frozenset({"chat", "small_change", "substantive"})
NOTE_PURPOSES = frozenset({"lock wait"})
# The kinds of a context birth: the three the schema's own CHECK admits and lib/telemetry/tokens.py
# writes.
CONTEXT_BIRTH_KINDS = frozenset({"spawn", "compaction", "resume"})
# One object serves every position of one vocabulary: a test compares the classes by identity.
WEIGHT_CLASS = _Vocabulary("weight class", WEIGHT_CLASSES)
NOTE_PURPOSE = _Vocabulary("note purpose", NOTE_PURPOSES)
CONTEXT_BIRTH = _Vocabulary("context birth kind", CONTEXT_BIRTH_KINDS)

# The columns of every merged table, by table. A column a migration adds is classified here in
# the change that adds it. `artifacts.artifact_id` is a local row id an export leaves out.
COLUMNS = {
    "tasks": ("origin", "task_id", "epoch", "status", "weight_class", "synthetic", "opened_at",
              "ended_at"),
    "sessions": ("session_id", "origin", "parent_session", "role", "role_table_version", "depth",
                 "core_head", "dirty", "harness_version", "task_origin", "task_id", "task_epoch",
                 "started_at", "host", "cost_usd", "tokens", "models"),
    "contours": ("contour_id", "parent_session", "role", "role_table_version", "weight_class",
                 "task_origin", "task_id", "task_epoch"),
    "events": ("event_id", "session_id", "kind", "source_key", "provenance", "time", "backref_id",
               "child_session_id", "fields"),
    "stages": ("task_origin", "task_id", "task_epoch", "stage_index", "status", "opened_event_id",
               "opened_at", "closed_at"),
    "difficulties": ("difficulty_id", "task_origin", "task_id", "task_epoch", "session_id",
                     "opened_at", "closed_at"),
    "reviews": ("review_id", "task_origin", "task_id", "task_epoch", "session_id", "verdict",
                "reviewed_at"),
    "spawns": ("spawn_id", "parent_session", "child_session_id", "role", "role_table_version",
               "spawned_at"),
    "token_usage": ("message_id", "session_id", "role", "role_table_version", "phase",
                    "phase_table_version", "input_tokens", "output_tokens", "cache_read_tokens",
                    "cache_write_tokens", "ts", "task_origin", "task_id", "task_epoch", "model",
                    "ts_ms", "copy_rank", "session_start_ms", "transcript", "byte_offset"),
    "compactions": ("compaction_id", "session_id", "compacted_at", "pre_tokens", "post_tokens",
                    "transcript"),
    "context_births": ("birth_id", "session_id", "kind", "born_at", "transcript", "task_origin",
                       "task_id", "task_epoch"),
    "judge_usage": ("usage_id", "ledger_row_id", "session_id", "judge", "ts", "has_usage",
                    "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                    "phase", "task_origin", "task_id", "task_epoch"),
    "causes": ("cause_id", "session", "difficulty_index", "cause_category",
               "cause_category_table_version", "machinery_induced", "mechanism",
               "mechanism_table_version", "functional_place", "functional_place_table_version",
               "cause_note", "origin", "imported", "provenance", "fixture_sha256", "fixture_row",
               "mechanism_basis", "place_basis", "alignment_session", "alignment_difficulty_index",
               "interval_minutes", "interval_unknown", "note_binding_salt", "note_binding"),
    "losses": ("session_id", "loss_mode", "loss_mode_table_version", "count"),
    "standing_surface": ("origin", "core_head", "bytes", "static_bytes", "hook_bytes", "session_id",
                         "measured_at"),
    "artifacts": ("artifact_id", "sha256", "kind", "task_origin", "task_id", "task_epoch", "text",
                  "created_at"),
}
# The columns declared with a numeric SQLite type (INTEGER, REAL).
NUMBER_COLUMNS = {
    "tasks": (),
    "sessions": ("role_table_version", "depth", "cost_usd"),
    "contours": ("role_table_version",),
    "events": (),
    "stages": ("stage_index",),
    "difficulties": (),
    "reviews": (),
    "spawns": ("role_table_version",),
    "token_usage": ("role_table_version", "phase_table_version", "input_tokens", "output_tokens",
                    "cache_read_tokens", "cache_write_tokens", "ts_ms", "copy_rank",
                    "session_start_ms", "byte_offset"),
    "compactions": ("pre_tokens", "post_tokens"),
    "context_births": (),
    "judge_usage": ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"),
    "causes": ("difficulty_index", "cause_category_table_version", "mechanism_table_version",
               "functional_place_table_version", "fixture_row", "alignment_difficulty_index",
               "interval_minutes"),
    "losses": ("loss_mode_table_version", "count"),
    "standing_surface": ("bytes", "static_bytes", "hook_bytes"),
    "artifacts": ("artifact_id",),
}
# The numeric columns the record holds to two values, a flag: the schema's own CHECK admits 0
# and 1 alone for all but `sessions.dirty`, which the sync writes as int(bool(...))
# (lib/telemetry/sync.py, _canon_state). A value outside them is refused here before a write
# could fail on it.
FLAG_COLUMNS = {
    "tasks": ("synthetic",),
    "sessions": ("dirty",),
    "causes": ("machinery_induced", "imported", "interval_unknown"),
    "judge_usage": ("has_usage",),
}
PATH_COLUMNS = frozenset({("token_usage", "transcript"), ("compactions", "transcript"),
                         ("context_births", "transcript")})
VOCAB_COLUMNS = {("tasks", "weight_class"): WEIGHT_CLASS, ("contours", "weight_class"): WEIGHT_CLASS,
                 ("context_births", "kind"): CONTEXT_BIRTH}
# The note of a cause and the text of an artifact are prose. The usage of a session is JSON
# text read as JSON (lib/telemetry/sync.py writes the shape lib/opencode_cost.py returns).
# The opening of a note's binding (the salt) leaves a record only in a transfer that opted
# in to text. The payload of an event is read member by member. The time of an event is the
# one column that may be empty: the record holds an event whose time no import has read yet.
OWN_CLASSES = {
    ("causes", "cause_note"): TEXT,
    ("artifacts", "text"): TEXT,
    ("causes", "note_binding_salt"): OPENING,
    ("events", "time"): INSTANT,
    ("sessions", "tokens"): TOKEN_COUNTS,
    ("sessions", "models"): MODEL_NAMES,
    ("events", "fields"): PAYLOAD,
}
# The positions that hold prose: what a transfer that did not opt in to text carries as the
# omission marker, never as the text.
TEXT_COLUMNS = frozenset((table, column) for (table, column), cls in OWN_CLASSES.items() if cls is TEXT)


def column_class(table: str, column: str) -> "_Class | None":
    """The class of one column's values; None when the lists do not name the column."""
    if column not in COLUMNS.get(table, ()):
        return None
    for classes in (OWN_CLASSES, VOCAB_COLUMNS):
        if (table, column) in classes:
            return classes[(table, column)]
    if column in FLAG_COLUMNS.get(table, ()):
        return FLAG
    if column in NUMBER_COLUMNS.get(table, ()):
        return NUMBER
    return PATH if (table, column) in PATH_COLUMNS else IDENT


def column_violation(table: str, column: str, value, with_text: bool = True) -> "str | None":
    """Why a transfer may not carry this column value, or None. None (an absent value) is carried.
    The payload of an event is left to payload_violation. A text column carries its text, and an
    opening column the opening, only in a transfer that opted in to text (`with_text`); the text
    is then the omission marker and the opening absent. The value itself is not named."""
    cls = column_class(table, column)
    if cls is None:
        return f"{table}.{column} is not classified at payload version {PAYLOAD_VERSION}"
    if value is None or cls is PAYLOAD:
        return None
    if not cls(value):
        return f"{table}.{column} holds a value that is no {cls.name}"
    if cls.text:
        if cause.unknown_omission(value):
            return f"{table}.{column} holds an omission marker of a version this Core does not hold"
        if not with_text and not cause.is_omitted(value):
            return f"{table}.{column} carries its text in a transfer that did not opt in to text"
    if cls.opening and not with_text:
        return f"{table}.{column} carries the opening of a note's binding in a transfer that did not opt in to text"
    return None


# The members an event of any kind may carry. `source_key`, `task_epoch` and the writer marker
# are stamped by the live emitter (lib/telemetry/live.py, emit.py); `backref` by the emitter or
# by the importer, on an event that names the ledger line it was rebuilt from. A kind does not
# classify them again.
ANY_MEMBERS = {"source_key": IDENT, emit.WRITER_MARKER: _Class("writer marker", _writer_marker),
               "task_epoch": IDENT, "backref": LINK}

_CRITIQUE = {name: IDENT for name in ("cause_category", "mechanism", "functional_place")}
_CRITIQUE.update({column: NUMBER for _, column in cause.VERSION_FIELDS.values()})
_CRITIQUE.update({"machinery_induced": FLAG, cause.NOTE_FIELD: TEXT, "difficulty_index": NUMBER,
                  "difficulty_uid": IDENT})
_SPAWN = {"role": IDENT, "kind": IDENT, "depth": NUMBER, "stage_index": NUMBER, "cost_usd": NUMBER,
          "duration_ms": NUMBER, "return_marker": IDENT, "child_session_id": IDENT}

# The members an event of each kind may carry, by kind. A member a writer adds is classified here
# in the change that adds it (scripts/tests/conftest.py holds every writer in a test to it).
EVENT_MEMBERS = {
    "session": {"depth": NUMBER, "task_id": IDENT, "linked": FLAG, "parent_session": IDENT},
    "task": {"action": IDENT, "task_id": IDENT, "epoch": IDENT, "synthetic": NUMBER},
    "check": {"check": IDENT, "venue": IDENT, "decision": IDENT, "reason": TEXT, "duration_s": NUMBER,
              "exit": NUMBER, "plan_digest": IDENT, "code_ref": IDENT},
    "command": {"command": IDENT, "outcome": IDENT, "node_before": IDENT, "node_after": IDENT,
                "duration_s": NUMBER, "recorder_s": NUMBER, "weight_class": WEIGHT_CLASS, "signal": NUMBER,
                "exit": NUMBER},
    "transition": {"command": IDENT, "from": IDENT, "to": IDENT},
    "report": {"view": IDENT, "session": IDENT},
    "gate": {"session": IDENT, "verb": IDENT, "gate": IDENT, "outcome": IDENT, "time": INSTANT},
    "decision": {"mechanism": IDENT, "event": IDENT, "decision": IDENT, "layer": IDENT, "test": FLAG,
                 # the recorder's own benchmark marks its rows (scripts/telemetry-bench.py)
                 "bench": FLAG},
    "judge": {"judge": IDENT, "timed_out": FLAG, "duration": NUMBER, "returncode": NUMBER,
              "prompt_chars": NUMBER, "invocation_id": IDENT},
    # A shell command read from a transcript: the program it ran and, for the two the record
    # reads by their subcommand, its verb (lib/telemetry/importer.py, _bash_fields).
    "bash": {"program": IDENT, "verb": IDENT, "exit": NUMBER},
    # A line the acceptance run leaves in its own private spool while it measures a lock wait.
    "note": {"purpose": NOTE_PURPOSE},
    "spawn": dict(_SPAWN),
    "spawn_cost": dict(_SPAWN),
    # A landing a session re-emitted after the push it records (a landed event lost with its
    # session) carries the instant of that push and says it is a recovery: the event's own time
    # is the later instant of the emission, so the two are kept apart.
    "landing": {"branch": IDENT, "tip": IDENT, "trunk": IDENT, "remote": IDENT, "outcome": IDENT,
                "duration_s": NUMBER, "pushed_head": IDENT, "fetched_base": IDENT,
                "pushed_at": IDENT, "recovery": FLAG},
    "precommit": {"duration_s": NUMBER, "exit": NUMBER},
    "critique": _CRITIQUE,
    "session_end": {"session": IDENT},
    "import.run": {"rows_added": NUMBER, "errors": NUMBER, "malformed_lines": NUMBER,
                   "complete": FLAG, "duration_s": NUMBER, "origin": IDENT},
    # The sync's four rows of its own carry the instant of the row in their payload beside the
    # column of every event (lib/telemetry/sync.py, _own_event), in the class of the column.
    "trigger.start": {"kind": IDENT, "session": IDENT, "time": INSTANT},
    "sync.commit": {"session": IDENT, "rows_inserted": NUMBER, "time": INSTANT},
    "sync.deferred": {"session": IDENT, "unreplayed_bytes": NUMBER, "phase": IDENT, "time": INSTANT},
    "sync.end": {"kind": IDENT, "trigger_start": IDENT, "max_lock_hold_ms": NUMBER,
                 "queue_wait_ms": NUMBER, "committed": NUMBER, "deferred": NUMBER, "retries": NUMBER,
                 "checkpoint_passes": NUMBER, "time": INSTANT},
}


def member_class(kind, name: str) -> "_Class | None":
    """The class of one member of a payload; None when the kind, or the member, is not classified."""
    return EVENT_MEMBERS.get(kind, {}).get(name) or ANY_MEMBERS.get(name)


def classified_kind(kind) -> bool:
    return isinstance(kind, str) and kind in EVENT_MEMBERS


def projected(kind: str, fields: dict, with_text: bool) -> dict:
    """The payload a transfer carries: every member as stored, and the omission marker in the place
    of a text member's value unless the transfer opted in to text. Projecting a payload again
    changes nothing. The payload is valid (payload_violation answered None)."""
    carried = {}
    for name, value in fields.items():
        cls = member_class(kind, name)
        carried[name] = (OMITTED_NOTE if isinstance(value, str) and not with_text else value) \
            if cls is not None and cls.text else value
    return carried


def payload_violation(kind, fields: dict, with_text: bool) -> "str | None":
    """Why a transfer may not carry this payload, or None: a kind, or a member, the lists do not
    name; a value its class does not admit; text in a transfer that did not opt in to text. The
    members are named; their values never."""
    if not classified_kind(kind):
        return f"is of kind {kind!r}, which payload version {PAYLOAD_VERSION} does not classify"
    if not isinstance(fields, dict):
        return "carries a payload that is no JSON object"
    unclassified = sorted(name for name in fields if member_class(kind, name) is None)
    if unclassified:
        return f"carries field(s) {unclassified!r} payload version {PAYLOAD_VERSION} does not classify"
    for name, value in fields.items():
        cls = member_class(kind, name)
        if value is None:
            continue
        if not cls(value):
            return f"carries {name!r}, which is no {cls.name}"
        if cls.text:
            if cause.unknown_omission(value):
                return f"carries {name!r}, an omission marker of a version this Core does not hold"
            if not with_text and not cause.is_omitted(value):
                return f"carries its text in {name!r} in a transfer that did not opt in to text"
    return None


def text_members() -> "dict[str, tuple[str, ...]]":
    """The members that hold prose, by kind: the places a transfer that did not opt in to text
    carries the omission marker in."""
    return {kind: tuple(sorted(name for name, cls in members.items() if cls.text))
            for kind, members in EVENT_MEMBERS.items() if any(cls.text for cls in members.values())}
