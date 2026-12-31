"""The `tokens` mode of the acceptance command: one path answers 0 on a valid private world, 1 on a
world altered in one place, naming its rule, and 2 where a source is absent; on the working
profile it names the live evidence it does not take and answers 2. The reconciliation of the
judge's dispatch attempts is judged apart from the product's own reading of the judge ledger."""
from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_telemetry_acceptance import _parse, _profile, command
from lib.telemetry import acceptance, acceptance_attempts as attempts, acceptance_tokens as tokens  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
TOKENS = ["tokens", "--task", "fixture-task", "--require-spawn", "--require-compaction", "--imported-coverage",
          "--bound-pr", "7", "--task-epoch-totals"]
LANDED = datetime(2026, 12, 1, 0, 11, 40, tzinfo=timezone.utc)


def _tokens(tmp_path, monkeypatch, argv=TOKENS) -> "tuple[int, dict]":
    """One run of the mode on a profile of the test's own whose telemetry directory stands for the
    working one."""
    _profile(tmp_path, monkeypatch)
    return command.run(_parse(argv))


def _world(name: str) -> dict:
    """The line of the matrix named `name`, read on a world of its own."""
    case = next(case for case in tokens.CASES if case[0] == name)
    with acceptance.OfflineGuard():
        return tokens._read_case(case)


def _rules(result: dict) -> set:
    return {tokens._name(line) for line in result["found"]}


def _id(case: tuple) -> str:
    return case[0].replace(" ", "-").replace("'", "")


def _written() -> "tuple":
    """A world of the fixture's valid line in a directory of the test's own: written, read once by
    the product's own collector, and one transcript then deleted, as every world of the matrix is."""
    base = tempfile.TemporaryDirectory(prefix="ctdb-tokens-")
    world = tokens._World(Path(base.name))
    world.write()
    tokens._collect(world)
    world.sources[tokens.GONE].unlink()
    return base, world


@pytest.mark.parametrize("case", tokens.CASES, ids=_id)
def test_each_world_answers_what_its_line_names(case):
    """Every world of the matrix is read by the one path. A world the fixture's rule conserves
    answers 0, a world altered in one place answers 1 naming each rule it differs by and nothing
    else, and a world without a source answers 2 naming it."""
    with acceptance.OfflineGuard():
        result = tokens._read_case(case)
    named = _rules(result) if case[3] == REJECTED else set(result["unreadable"])
    assert (result["exit"], named) == (case[3], set(case[4])), result


def test_the_valid_world_is_read_by_the_product_and_reconciled_before_it_answers_0():
    """On the valid world the product's two routes answer 0 and what they read is reconciled with
    the tables of the fixture: the tokens of each epoch, the judge tokens only the ledger
    reports, the judge ledger against the rule the product documents for itself."""
    result = _world("baseline")
    assert (result["exit"], result["found"], result["unreadable"]) == (PROVED, [], []), result
    assert {route: reading["exit"] for route, reading in result["product"].items()} == {"task": 0, "landing": 0}
    read = result["product"]["task"]["reading"]
    assert (read["conserved"], read["cells"], read["judge_calls"]) == (
        True, tokens._cells(tokens.MESSAGES), len(tokens.ATTEMPTS)), read


def test_a_passing_reading_that_differs_from_the_world_is_a_rejection_of_the_path(monkeypatch):
    """The path holds a passing reading of the product against the world it was taken on: a reading
    that differs in one place from what the world holds makes the path answer 1, naming the place."""
    read = tokens._read

    def doctored(world, route, asked):
        code, reading, stderr = read(world, route, asked)
        return code, {**reading, "judge_calls": 0} if route == "task" else reading, stderr

    monkeypatch.setattr(tokens, "_read", doctored)
    result = _world("baseline")
    assert (result["exit"], _rules(result)) == (REJECTED, {"the judge calls"}), result


def _named(hold, world, code, reading) -> set:
    return {tokens._name(line) for line in hold(world, code, reading, "")}


@pytest.mark.parametrize("route, place, other, rule", [
    ("task", "cells", {}, "the cells by role and phase"),
    ("task", "judge_usage", dict.fromkeys(tokens.COLUMNS, 0), "the judge's tokens"),
    ("task", "judge_calls", 0, "the judge calls"),
    ("task", "births", {}, "the births of a context"),
    ("task", "actual", dict.fromkeys(tokens.COLUMNS, 0), "the actual side"),
    ("task", "deleted_sources", [], "the sources lost after their read"),
    ("task", "unexpected_judge_count", 5, "the judge rows no event names"),
    ("landing", "covered", 3, "the transcripts covered"),
    ("landing", "uncovered", [{"transcript": "a.jsonl", "reason": "never_read"}], "the transcripts uncovered"),
    ("landing", "judge", {"lines": 0}, "the judge lines read"),
], ids=["cells", "judge-usage", "judge-calls", "births", "actual-side", "lost-sources", "rows-no-event-names",
        "covered", "uncovered", "ledger-lines"])
def test_what_the_product_read_is_held_against_the_tables_of_the_world(route, place, other, rule):
    """On a valid world the product's reading as it gave it is held against nothing left to say; a
    reading that differs in one place from what the world holds is named for that place. The holds
    are judged apart from the product's own verdict."""
    with acceptance.OfflineGuard():
        base, world = _written()
        try:
            code, reading, _ = tokens._read(world, route, tokens.FULL)
            hold = tokens.HOLDS[route]
            assert (code, _named(hold, world, code, reading)) == (PROVED, set())
            doctored = ({**reading, "judge": {**reading["judge"], **other}} if place == "judge"
                        else {**reading, place: other})
            assert rule in _named(hold, world, code, doctored), (place, _named(hold, world, code, doctored))
        finally:
            base.cleanup()


def test_two_lines_of_one_pinned_invocation_are_two_rows_and_one_invocation():
    """Two dispatches under one invocation the order pins are two attempts: the rows of their
    lines are counted apart from the distinct invocations that carry them."""
    counted = _world("two lines of one pinned invocation")["attempts"]
    assert counted["pinned"] == {"rows": 2, "invocations": ["inv-x1"], "known_without_line": []}
    assert counted["excused"] == {"usage_not_requested_before_fix": 1, "pre_fix_writer:not_requested": 2}
    assert counted["attempts"]["invocations_with_several_attempts"] == 1


@pytest.mark.parametrize("name, rule", [
    ("an attempt the inventory does not list", "a ledger line no attempt of the inventory names"),
    ("an inventory whose scope ends before the last attempt",
     "attempts outside the inventory's scope are unknown, never none"),
    ("an inventory without a scope", "the inventory states no scope"),
], ids=["attempt-not-listed", "scope-ends-early", "no-scope"])
def test_an_inventory_covering_less_than_the_ledger_is_refused_never_read_as_none(name, rule):
    """A dispatch the inventory does not list and an attempt past the end of its scope are attempts
    whose existence is unknown: the path refuses them. The product's own two routes read no
    inventory and answer 0 on each of these worlds."""
    result = _world(name)
    assert (result["exit"], _rules(result)) == (REJECTED, {rule}), result
    assert {route: reading["exit"] for route, reading in result["product"].items()} == {"task": 0, "landing": 0}


def test_a_line_the_product_excuses_is_refused_by_the_reconciliation_alone():
    """A line that never asked for its usage and carries a time without an offset: the product
    files it as written before the fix and its two routes answer 0, where the reconciliation
    refuses the line, its inventory attempt and nothing else."""
    result = _world("a line whose time has no offset")
    assert {route: reading["exit"] for route, reading in result["product"].items()} == {"task": 0, "landing": 0}
    assert (result["exit"], _rules(result)) == (
        REJECTED, {"a judge line without a correct time", "an inventory attempt without a correct time"}), result


@pytest.mark.parametrize("source, _", tokens.SOURCES, ids=lambda source: source[0].replace(" ", "-").replace("'", ""))
def test_nothing_is_read_while_one_source_is_absent(source, _):
    """A source taken away is missing evidence: no ledger line, no route of the product and no
    landing record is read, and the source is named."""
    result = _world(f"the {source} taken away")
    assert result["sources"] == [f"missing source: {source}"]
    assert (result["exit"], result["found"], result["product"], result["attempts"]) == (MISSING, [], {}, None), result


def test_the_mode_names_the_live_evidence_it_does_not_take_and_answers_2(tmp_path, monkeypatch):
    """The matrix is read and then the same path is turned on the profile: the working record is
    not read under the guard and four sources the product does not resolve are absent, so no
    live obligation is met and the mode answers 2 naming each."""
    code, report = _tokens(tmp_path, monkeypatch)
    assert "tokens" not in command.undelivered()
    assert code == MISSING, report
    assert (report["matrix"]["defects"], len(report["matrix"]["cases"])) == ([], len(tokens.CASES))
    owed = report["missing_inputs"]
    assert [(row["source"], row["status"]) for row in owed] == [(source, "unavailable") for source in tokens.LIVE]
    assert [row["obligation"] for row in owed] == list(tokens.LIVE.values())
    # what the run could not take is what the command's rows of owed evidence name
    assert {("tokens", "live evidence", row["source"], row["obligation"]) for row in owed} == {
        (row["mode"], row["kind"], row["source"], row["obligation"])
        for row in command.owed() if row["mode"] == "tokens"}
    assert report["diagnostic"] == f"missing input: live evidence for tokens: {tokens.LIVE['record']}"
    absent = {source for source, state in report["sources"].items() if state == "absent"}
    assert {"record", "inventory of the judge's dispatch attempts", "landing record",
            "pinned invocations"} <= absent, report["sources"]


def test_a_value_the_order_gives_no_meaning_is_refused_before_any_world_is_read(tmp_path, monkeypatch):
    """A delivery that is no number above zero and a task named by nothing are refused as option
    values; no world of the matrix is read for them."""
    monkeypatch.setattr(tokens, "_matrix", lambda: pytest.fail("the matrix was read"))
    for index, (argv, refused) in enumerate(((["tokens", "--bound-pr", "0"], "--bound-pr 0 is no delivery"),
                                             (["tokens", "--task", " "], "--task names no task"))):
        code, report = _tokens(tmp_path / f"run-{index}", monkeypatch, argv)
        assert (code, report["refused"]) == (MISSING, [refused]), report
        assert report["diagnostic"] == f"unrecognized option value: {refused}"


def test_a_world_answering_otherwise_than_its_line_is_a_defect_of_the_fixture(tmp_path, monkeypatch):
    """The matrix judges the fixture as much as the product: a world whose line says 0 where the
    path answers 1 makes the mode answer 2 naming the world, never 0."""
    def misled(case):
        return case[:3] + (PROVED, (), case[5]) if case[0] == "a line whose host nobody names" else case

    monkeypatch.setattr(tokens, "CASES", tuple(misled(case) for case in tokens.CASES))
    code, report = _tokens(tmp_path, monkeypatch)
    assert code == MISSING, report
    assert len(report["matrix"]["defects"]) == 1
    assert report["matrix"]["defects"][0].startswith(
        "the fixture's case 'a line whose host nobody names' answers 1 where 0 is expected: ")
    assert report["diagnostic"] == report["matrix"]["defects"][0]


@pytest.mark.parametrize("ts, expected", [
    (1796083900, datetime(2026, 12, 1, 0, 11, 40, tzinfo=timezone.utc)),
    ("2026-12-01T00:11:40+00:00", datetime(2026, 12, 1, 0, 11, 40, tzinfo=timezone.utc)),
    ("2026-12-01T03:11:40+03:00", datetime(2026, 12, 1, 0, 11, 40, tzinfo=timezone.utc)),
    ("2026-12-01T00:11:40", None),
    ("yesterday", None),
    (True, None),
    (None, None),
], ids=["epoch", "utc", "offset", "no-offset", "malformed", "boolean", "missing"])
def test_a_time_is_taken_only_with_its_offset(ts, expected):
    assert attempts.moment(ts) == expected


def _line(reason="not_requested", when=LANDED, marked=False, schema=True) -> dict:
    return {"reason": reason, "when": when, "marked": marked, "schema": schema}


@pytest.mark.parametrize("line, bound, expected", [
    (_line(schema=False), None, (attempts.OLDER_THAN_SCHEMA, None)),
    (_line(reason=None), LANDED, (None, "a judge line without usage names no reason")),
    *([(_line(reason=reason), None, (reason, None)) for reason in attempts.ANSWERED_BADLY]),
    (_line(reason="usage_unavailable:cursor"), None, ("usage_unavailable:cursor", None)),
    (_line(reason="usage_unavailable:fixture-host"), None,
     (None, "a judge line without usage names no documented exception: usage_unavailable:fixture-host")),
    (_line(marked=True), LANDED, (None, "a not_requested line marked by the fixed writer")),
    (_line(when=None), LANDED, (None, "a not_requested line without a correct time")),
    (_line(), None, (None, "a not_requested line no landing record places")),
    (_line(when=datetime(2026, 12, 1, 0, 11, 30, tzinfo=timezone.utc)), LANDED, (attempts.BEFORE_FIX, None)),
    (_line(when=LANDED), LANDED, (attempts.PRE_FIX_WRITER, None)),
    (_line(when=datetime(2026, 12, 1, 0, 11, 50, tzinfo=timezone.utc)), LANDED, (attempts.PRE_FIX_WRITER, None)),
], ids=["older-than-schema", "no-reason", "timed-out", "raised", "unparsed", "no-usage", "named-host",
        "unnamed-host", "marked", "no-time", "no-landing-record", "before-the-landing",
        "at-the-landing", "after-the-landing"])
def test_an_exception_is_evidenced_by_its_reason_its_time_its_host_and_its_marker(line, bound, expected):
    assert attempts.excuse(line, bound) == expected


def test_an_inventory_line_of_no_known_kind_is_refused(tmp_path):
    """The inventory is read as a scope and attempts; a line of another kind is no inventory."""
    path = tmp_path / "inventory.jsonl"
    path.write_text('{"kind": "scope", "from": "2026-12-01T00:00:00+00:00", "to": "2026-12-01T01:00:00+00:00"}\n'
                    '{"kind": "attempt", "attempt": "a1", "invocation_id": "i1", "judge": "j", '
                    '"ts": "2026-12-01T00:11:40+00:00"}\n')
    read = attempts.read_inventory(path)
    assert (len(read["attempts"]), read["attempts"][0]["attempt"], read["scope"][1]) == (
        1, "a1", datetime(2026, 12, 1, 1, tzinfo=timezone.utc))
    # An inventory that is not there is named by the path before anything is read, never as empty.
    with pytest.raises(FileNotFoundError):
        attempts.read_inventory(tmp_path / "absent.jsonl")
    path.write_text('{"kind": "retry"}\n')
    with pytest.raises(ValueError, match="no known kind"):
        attempts.read_inventory(path)
    path.write_text("[]\n")
    with pytest.raises(ValueError, match="no object"):
        attempts.read_inventory(path)
