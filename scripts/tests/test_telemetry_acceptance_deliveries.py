"""The `deliveries` mode of the acceptance command: it answers 2 and names the live evidence it does
not take when every reading of private repositories holds, 2 where the options are not those of
the order, and 1 where one of its own faults is read in place. The contract command of the order
reaches the family through its switch of the authorization chain. Each rule of the reading refuses
on its own: a commit another object shares a prefix with, a symbolic name, a pair that names one
commit, a repository that is shallow, a result that is not passing, a record of another shape and
a command that fails on one record."""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from test_telemetry_acceptance import INVOCATIONS, VERIFY, _parse, _profile, command
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_deliveries as deliveries  # noqa: E402
from lib.telemetry import acceptance_history as history  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
LINE = ["deliveries", "--task", "core-telemetry-db", "--through-pr", "16", "--require-agreed-k1"]
FAMILY = deliveries.FAMILY
OWN = ("--require-agreed-k1",)
SHARED = ("--verify-authorization-chain",)
CANNOT = "the delivery cannot be read: "


def _owed(report: dict) -> list:
    return [(row["source"], row["obligation"]) for row in report["missing_inputs"]]


def test_the_mode_names_the_live_evidence_it_does_not_take_and_answers_2(tmp_path, monkeypatch):
    """Every private reading holds and still the mode is no proof of the recorded deliveries: no
    record, no store of results and no delivery tree is read in this version. The mode answers 2
    and names each live obligation by the source that would hold it."""
    _profile(tmp_path, monkeypatch)
    code, report = command.run(_parse(LINE))
    assert "deliveries" not in command.undelivered()
    assert code == MISSING and report["ok"] is False, report
    held = [entry for entry in report["families"] if entry["family"] == FAMILY.name]
    assert [entry["kind"] for entry in held] == ["proved"] * (1 + len(FAMILY.faults))
    expected = [(FAMILY.name, FAMILY.live[0]), *deliveries.LIVE.items()]
    assert _owed(report) == expected
    assert report["diagnostic"] == f"missing input: live evidence for {expected[0][0]}: {expected[0][1]}"
    # what the run could not take is what the command's rows of owed evidence name
    assert {("deliveries", "live evidence", source, obligation) for source, obligation in _owed(report)} == {
        (row["mode"], row["kind"], row["source"], row["obligation"])
        for row in command.owed() if row["mode"] == "deliveries" and row["kind"] == "live evidence"}


@pytest.mark.parametrize("argv, refused", [
    (LINE[:-1], ["unrecognized options: --require-agreed-k1 is not asked"]),
    (["deliveries", "--task", "another-task", "--through-pr", "16", "--require-agreed-k1"],
     ["unrecognized option value: --task another-task is not the order's core-telemetry-db"]),
    (["deliveries", "--task", "core-telemetry-db", "--through-pr", "15", "--require-agreed-k1"],
     ["unrecognized option value: --through-pr 15 is not the order's 16"]),
    (["deliveries", "--task", "core-telemetry-db", "--through-pr", "0", "--require-agreed-k1"],
     ["missing input: --through-pr is not given"]),
], ids=["no switch", "another task", "an earlier delivery", "no delivery"])
def test_options_that_are_not_the_order_s_are_refused_before_any_reading_is_taken(
    tmp_path, monkeypatch, argv, refused,
):
    """The readings are asked with their switch, for the task and the last delivery of the order.
    The line without its switch, another task, an earlier delivery and no delivery at all are
    refused as options, and no repository is read for them."""
    monkeypatch.setattr(acceptance, "run_guarded", lambda *arguments: pytest.fail("a reading was taken"))
    _profile(tmp_path, monkeypatch)
    code, report = command.run(_parse(argv))
    assert (code, report["refused"]) == (MISSING, refused), report
    assert report["diagnostic"] == refused[0]


def test_the_contract_command_of_the_order_holds_the_reading_of_the_recorded_deliveries(
    tmp_path, monkeypatch,
):
    """The contract command of the stage, word for word as the order gives it, has no switch of
    this family's own: it reaches the family through the switch of the authorization chain. The
    report of the run holds the family, its positive reading and one refused reading for each of
    its faults. The negative control of the stage reads the family beside the fault it names and
    is refused by that fault alone."""
    assert f"contracts {VERIFY}" in INVOCATIONS and "--require-agreed-k1" not in VERIFY
    _profile(tmp_path, monkeypatch)
    code, report = command.run(_parse(["contracts", *VERIFY.split()]))
    assert code == PROVED, report["diagnostic"]
    held = [entry for entry in report["families"] if entry["family"] == FAMILY.name]
    assert [entry["kind"] for entry in held] == ["proved"] * (1 + len(FAMILY.faults))
    assert (held[0]["modes"]["deliveries"], held[0]["modes"]["second_parent_only"]) == (3, 1)
    for fault, entry in zip(FAMILY.faults, held[1:], strict=True):
        assert entry["diagnostic"].startswith(f"fault {fault!r} rejected: {fault}: "), entry["diagnostic"]
    code, report = command.run(_parse(["contracts", *VERIFY.split(), "--fault", "failed-command-counted"]))
    assert code == REJECTED, report["diagnostic"]
    assert [(entry["family"], entry["kind"]) for entry in report["families"]
            if entry["family"] == FAMILY.name] == [(FAMILY.name, "proved")]


def test_the_row_of_the_contract_command_names_each_option_the_command_takes():
    """The table of the interface lists the options of every mode. The parser of the contract
    command takes its switches from the families and not from its row, so the row is read by
    people alone: it names exactly the options the parser of the command takes, each switch of
    the families among them."""
    row = {option.rstrip("=#") for option in command.MODES["contracts"].split()}
    subparsers, = [action for action in command.build_parser()._actions
                   if isinstance(action, argparse._SubParsersAction)]
    taken = {option for action in subparsers.choices["contracts"]._actions for option in action.option_strings}
    assert row == taken - {"-h", "--help"}
    assert set(command.FAMILY_FLAGS.values()) <= row


@pytest.mark.parametrize("switch", [OWN, SHARED], ids=["its own switch", "the shared switch"])
@pytest.mark.parametrize("fault", FAMILY.faults)
def test_each_fault_is_refused_by_the_family_alone_and_names_itself_first(tmp_path, monkeypatch, switch, fault):
    """Each fault of the family is refused when it is read alone under either switch that enables
    the family, and the rejection names that fault first. A family sharing the switch is read
    beside it and proves."""
    _profile(tmp_path, monkeypatch)
    code, report = command.run(_parse(["contracts", "--offline", *switch, "--fault", fault]))
    assert code == REJECTED, report
    faulted = [entry for entry in report["families"] if entry["family"] == FAMILY.name]
    assert [(entry["kind"], entry["diagnostic"][:len(fault) + 2]) for entry in faulted] == [("rejected", f"{fault}: ")]
    shared = [(entry["family"], entry["kind"]) for entry in report["families"]
             if entry["family"] != FAMILY.name and entry["kind"] != "proved"]
    assert shared == []


# The readings of one record, each judged on a repository of the test's own.
def _model(root, **messages) -> dict:
    """The chain of the fixture with a passing result recorded for every commit made for each
    delivery. `messages` gives the messages of the side delivery and of the merge."""
    model = deliveries._chain(root, **messages)
    deliveries._with_results(model)
    return model


def _walks(reading: dict, positions) -> list:
    """The commits read for the records at `positions`, numbered from 1, each walk as a sorted
    set: the order of a walk is no part of the reading."""
    return [sorted(reading["readings"][position - 1]["walked"]) for position in positions]


def _neighbours(reading: dict, model: dict) -> bool:
    """Whether the first and the third record keep exactly the commits made for them."""
    return _walks(reading, (1, 3)) == [sorted(made) for made in model["made"][::2]]


def _blob_sharing(prefix: str) -> str:
    """The text of a blob whose id starts with `prefix`, by the hash Git takes for a blob and
    computed here, not read back from Git."""
    for number in range(4_000_000):
        content = f"no commit: a blob that shares the prefix {number}\n"
        encoded = content.encode()
        digest = hashlib.sha1(b"blob %d\0" % len(encoded) + encoded).hexdigest()
        if digest.startswith(prefix):
            return content
    raise AssertionError(f"no blob was found whose id starts with {prefix}")


def test_an_id_that_a_blob_shares_is_no_commit_and_nothing_is_read_in_its_place(tmp_path):
    """A record names a commit by the four digits a blob of the same repository shares. Before
    the blob is there the digits are the commit; with it there the name is no one commit, and Git
    says so. The record is refused for itself while the other records keep their readings, and the
    full id still names the commit."""
    model = _model(tmp_path / "chain")
    repo, held = model["repo"], model["deliveries"][0]["head"]
    assert deliveries.full_commit(repo, held[:4]) == held
    blob = _blob_sharing(held[:4])
    written = history._run(["-C", str(repo), "hash-object", "-w", "--stdin"], history._git_env(), text=True,
                           input=blob)
    assert written.returncode == 0 and written.stdout.strip().startswith(held[:4])
    with pytest.raises(acceptance.ContractError) as refused:
        deliveries.full_commit(repo, held[:4])
    assert str(refused.value).startswith(f"'{held[:4]}' names no one commit of the repository: ")
    assert "ambiguous" in str(refused.value)
    assert deliveries.full_commit(repo, held) == held
    records = [model["deliveries"][0], {**model["deliveries"][1], "base": held[:4]}, model["deliveries"][2]]
    reading = deliveries.deliveries_reading(repo, records)
    assert len(reading["refusals"]) == 1
    assert reading["refusals"][0].startswith(
        f"record 2: {CANNOT}'{held[:4]}' names no one commit of the repository")
    assert not reading["readings"][1]["walked"] and _neighbours(reading, model)


def test_a_ref_named_as_an_id_is_not_read_and_the_id_names_its_own_commit(tmp_path):
    """A branch may be named by hexadecimal digits. Named by the eight digits of one commit and
    pointing at another, it leaves the digits the prefix of that one commit, which they name.
    Named by digits no object carries, it makes the digits name no commit at all, although Git
    reads the commit of the branch for them. A record is refused by such digits and reads no walk,
    and a record naming the commit the digits belong to reads that commit."""
    model = _model(tmp_path / "chain")
    repo, held, other = model["repo"], model["deliveries"][0]["head"], model["deliveries"][2]["head"]
    assert held[:8] != other[:8]
    history.git_read(repo, "branch", held[:8], other)
    history.git_read(repo, "branch", "abcd2345", held)
    assert deliveries.full_commit(repo, held[:8]) == held
    refused = "'abcd2345' names no one commit of the repository: no object carries the prefix"
    with pytest.raises(acceptance.ContractError) as outside:
        deliveries.full_commit(repo, "abcd2345")
    assert str(outside.value) == refused
    records = [{**model["deliveries"][0], "head": held[:8]},
               {**model["deliveries"][1], "base": "abcd2345"}, model["deliveries"][2]]
    reading = deliveries.deliveries_reading(repo, records)
    assert reading["refusals"] == [f"record 2: {CANNOT}{refused}"], reading["refusals"]
    assert not reading["readings"][1]["walked"]
    assert _walks(reading, (1, 3)) == [sorted(model["made"][0]), sorted(model["made"][2])]


LABELS = ("the eight digits of its id", "all forty digits", "three digits", "one digit more than forty",
          "uppercase digits", "a symbolic head", "a symbolic parent", "a branch", "the tree of the commit",
          "an id the repository does not hold")


def _names(model: dict) -> dict:
    """For each label: what a record names and what the reader answers, `None` where the name is
    the commit read in full."""
    repo, held = model["repo"], model["deliveries"][0]["head"]
    branch = history.git_read(repo, "branch", "--show-current")
    unheld = held[:18] + ("0" if held[18] != "0" else "1") + held[19:]
    tree = history.git_read(repo, "rev-parse", f"{held}^{{tree}}")
    answers = ((held[:8], None), (held, None), (held[:3], f"'{held[:3]}' is no commit id"),
               (held + "0", f"'{held}0' is no commit id"), (held.upper(), f"'{held.upper()}' is no commit id"),
               ("HEAD", "'HEAD' is no commit id"), ("HEAD~1", "'HEAD~1' is no commit id"),
               (branch, f"'{branch}' is no commit id"),
               (tree, f"'{tree}' names no commit: the object is a tree"),
               (unheld, f"'{unheld}' names no one commit of the repository"))
    return dict(zip(LABELS, answers, strict=True))


@pytest.mark.parametrize("label", LABELS)
def test_a_record_names_a_commit_by_its_id_and_by_nothing_else(tmp_path, label):
    """What a record may name a commit by and what it may not, each read on its own. A short
    hexadecimal id that is unique and the full id are the commit. Digits too few or too many,
    uppercase digits, a symbolic name, an object of another kind and an id the repository does not
    hold are refused, each by its own reason, and nothing is read in their place."""
    model = _model(tmp_path / "chain")
    repo = model["repo"]
    named, answer = _names(model)[label]
    if answer is None:
        assert deliveries.full_commit(repo, named) == model["deliveries"][0]["head"]
        return
    with pytest.raises(acceptance.ContractError) as refused:
        deliveries.full_commit(repo, named)
    assert str(refused.value).startswith(answer)
    records = [model["deliveries"][0], {**model["deliveries"][1], "base": named}, model["deliveries"][2]]
    reading = deliveries.deliveries_reading(repo, records)
    assert len(reading["refusals"]) == 1, reading["refusals"]
    assert reading["refusals"][0].startswith(f"record 2: {CANNOT}{answer}")
    assert not reading["readings"][1]["walked"] and _neighbours(reading, model)


def test_a_pair_that_is_no_range_of_the_history_is_refused_for_its_record_alone(tmp_path):
    """Three pairs that name no commits of one delivery: the head as the base, so that the record
    names one commit twice; the pair the other way round; and a base that is the head of a later
    delivery. Each is refused for its record alone by its own reason, and the other records keep
    their readings."""
    model = _model(tmp_path / "chain")
    repo, (first, second, third) = model["repo"], model["deliveries"]
    cases = ((1, {**first, "base": third["head"]},
              f"the base {third['head'][:12]} is no ancestor of the head {first['head'][:12]}"),
             (2, {**second, "base": second["head"], "head": second["base"]},
              f"the base {second['head'][:12]} is no ancestor of the head {second['base'][:12]}"),
             (3, {**third, "base": third["head"]}, "the base and the head name one commit: the delivery holds no commit"))
    for position, changed, reason in cases:
        records = [changed if index == position - 1 else record
                   for index, record in enumerate(model["deliveries"])]
        reading = deliveries.deliveries_reading(repo, records)
        assert reading["refusals"] == [f"record {position}: {CANNOT}{reason}"], (position, reading["refusals"])
        assert not reading["readings"][position - 1]["walked"]
        assert _walks(reading, (index + 1 for index in range(len(records)) if index != position - 1)) == [
            sorted(made) for index, made in enumerate(model["made"]) if index != position - 1]


def test_a_record_read_in_a_shallow_repository_is_refused_and_read_as_no_clean_history(tmp_path):
    """A shallow clone of the chain keeps the head of the third delivery and its first parent and
    stands in for none of the commits behind them: the history between the two commits of the
    record is cut. The record is refused there for the shallow history alone, where the same
    record read in the complete repository is admitted."""
    model = _model(tmp_path / "chain")
    repo, third = model["repo"], model["deliveries"][2]
    clone = tmp_path / "clone"
    clone.mkdir()
    done = history._run(["clone", "-q", "--no-local", "--depth", "2", f"file://{repo}", str(clone)],
                        history._git_env(), text=True)
    assert done.returncode == 0, done.stderr
    assert history.git_read(clone, "rev-parse", "--is-shallow-repository") == "true"
    assert [history.git_read(clone, "rev-parse", name) for name in (third["base"], third["head"])] == [
        third["base"], third["head"]]
    assert deliveries.deliveries_reading(clone, [third])["refusals"] == [
        "record 1: the delivery cannot be read: the repository is shallow: "
        "the history between the commits is not complete"]
    assert deliveries.deliveries_reading(repo, [third])["refusals"] == []


@pytest.mark.parametrize("left_out", ["the side delivery", "the merge", "the merge and the side delivery"])
def test_a_walk_that_leaves_commits_out_is_no_census_whatever_it_holds(tmp_path, left_out):
    """The second delivery read by a walk that reaches fewer commits than the history between its
    pair holds: the side delivery that only the second parent reaches, the merge, or both. Each
    walk is refused for the commits it misses, although every commit it names carries a Task
    trailer and has a passing result; the complete walk is refused by nothing."""
    model = _model(tmp_path / "chain")
    repo, second = model["repo"], model["deliveries"][1]
    complete = history.walked_trailers(repo, second["base"], second["head"])
    side, merge = model["created"][2], second["head"]
    left = {"the side delivery": [side], "the merge": [merge], "the merge and the side delivery": [merge, side]}[
        left_out]
    partial = {commit: trailer for commit, trailer in complete.items() if commit not in left}
    assert history.chain_refusals(partial, {commit: {"exit": 0} for commit in partial}) == []
    assert deliveries.census_refusals(repo, second["base"], second["head"], partial) == [
        f"the walk misses {len(left)} commit(s) rev-list names: {[commit[:12] for commit in sorted(left)]}"]
    assert deliveries.census_refusals(repo, second["base"], second["head"], complete) == []


def test_a_walk_that_holds_a_commit_rev_list_does_not_name_is_no_census(tmp_path):
    """A walk with one commit more than the history between its pair holds: a commit made for
    the third delivery, put into the walk of the second. The walk is refused for that commit,
    although every commit it names carries a Task trailer and has a passing result."""
    model = _model(tmp_path / "chain")
    repo, second = model["repo"], model["deliveries"][1]
    walked = history.walked_trailers(repo, second["base"], second["head"])
    stranger = model["created"][4]
    wider = {**walked, stranger: "fixture"}
    assert history.chain_refusals(wider, {commit: {"exit": 0} for commit in wider}) == []
    assert deliveries.census_refusals(repo, second["base"], second["head"], wider) == [
        f"the walk holds 1 commit(s) rev-list does not name: ['{stranger[:12]}']"]


@pytest.mark.parametrize("call", [("rev-list", "{base}..{head}"), ("rev-list", "--first-parent", "{base}..{head}")],
                         ids=["the census", "the first parents"])
def test_a_command_that_fails_on_one_record_refuses_that_record_and_no_other(tmp_path, monkeypatch, call):
    """A command of Git that fails while the second record is read refuses that record alone by
    the command's own reason: the census of the pair, or the list of its first parents. The
    records before and after keep their complete readings."""
    model = _model(tmp_path / "chain")
    repo, second = model["repo"], model["deliveries"][1]
    assert deliveries.deliveries_reading(repo, model["deliveries"])["refusals"] == []
    failing = tuple(word.format(base=second["base"], head=second["head"]) for word in call)
    real = history.git_read

    def failing_read(path, *arguments, **keywords):
        if path == repo and arguments == failing:
            raise acceptance.ContractError("git rev-list failed: fixture")
        return real(path, *arguments, **keywords)

    monkeypatch.setattr(history, "git_read", failing_read)
    reading = deliveries.deliveries_reading(repo, model["deliveries"])
    assert reading["refusals"] == [f"record 2: {CANNOT}git rev-list failed: fixture"]
    assert not reading["readings"][1]["walked"] and _neighbours(reading, model)


def test_the_first_parents_are_read_newest_first_and_give_the_chronology_of_the_deliveries(tmp_path):
    """Each record lists the commits a first-parent walk of its pair reaches, newest first, as
    `git rev-list` lists them. Read backwards from the first delivery on they give the order the
    commits were made in. A commit that only a second parent reaches is in none of the lists and
    is counted beside them."""
    model = _model(tmp_path / "chain")
    repo, records = model["repo"], model["deliveries"]
    reading = deliveries.deliveries_reading(repo, records)
    assert reading["refusals"] == []
    created, merge = model["created"], records[1]["head"]
    assert [entry["first_parents"] for entry in reading["readings"]] == [
        [created[0]], [merge, created[1]], [created[4]]]
    assert [commit for entry in reading["readings"] for commit in reversed(entry["first_parents"])] == (
        model["first_parent"])
    assert created[2] not in [commit for entry in reading["readings"] for commit in entry["first_parents"]]
    assert (reading["commits"], reading["first_parents"]) == (len(created), len(model["first_parent"]))


NOT_PASSING = ({"exit": 1}, {}, None, {"exit": False}, {"exit": "0"}, {"exit": 0.0})
FAILED_LABELS = ("a failed exit", "an empty dictionary", "nothing", "the exit False", "the exit as text",
                 "the exit as a float")


@pytest.mark.parametrize("result", NOT_PASSING, ids=FAILED_LABELS)
@pytest.mark.parametrize("made", [0, 2], ids=["a commit with its own Task trailer", "the merge the agreement names"])
def test_a_result_that_is_no_passing_result_is_refused_for_its_commit_alone(tmp_path, result, made):
    """A result recorded for one commit of the second delivery that is no passing result, each
    on its own, read for a commit that carries its own Task trailer and for the merge the
    agreement names. The agreement excuses a missing trailer and no result that does not pass:
    each result is refused by one line under the second delivery alone and the walk stays
    whole, and the first and the third delivery keep their clean readings. Under no agreement
    the merge is refused for its missing trailer beside its result."""
    model = _model(tmp_path / "chain", merge="missing")
    repo, records, second = model["repo"], model["deliveries"], model["deliveries"][1]
    commit = model["made"][1][made]
    second["results"] = {**second["results"], commit: result}
    refused = f"record 2: 1 walked commit(s) hold a recorded result that is not passing: ['{commit[:12]}']"
    reading = deliveries.deliveries_reading(repo, records, (second["head"],))
    assert (reading["refusals"], _walks(reading, (2,))) == ([refused], [sorted(model["made"][1])])
    assert _neighbours(reading, model)
    if made == 2:
        assert deliveries.deliveries_reading(repo, records)["refusals"] == [
            f"record 2: {commit[:12]} carries no Task trailer", refused]


@pytest.mark.parametrize("side", ["trailered", "missing"],
                         ids=["a side delivery with its own Task trailer", "a side delivery without one"])
@pytest.mark.parametrize("agreed_by", [0, 1, 2, 3], ids=["nothing", "the side delivery", "the merge", "both"])
def test_the_agreement_reaches_a_missing_task_trailer_and_no_missing_check(tmp_path, side, agreed_by):
    """The second delivery holds a merge without a Task trailer and a side delivery with or
    without one. The agreement names commits by their full ids: what it excuses is the trailer
    of each commit it names and nothing else, so under every agreement the delivery is refused
    for the trailer of each commit lacking one that it does not name. It excuses no missing
    check: with the result of any commit of the delivery left out, the delivery is refused for
    that result first, whatever is agreed. The walk and the other two deliveries are read the
    same under every agreement."""
    model = _model(tmp_path / "chain", side=side, merge="missing")
    repo, records, second = model["repo"], model["deliveries"], model["deliveries"][1]
    made = model["made"][1]
    side_commit, merge = made[1], made[2]
    lacking = ([] if side == "trailered" else [side_commit]) + [merge]
    agreed = ((), (side_commit,), (merge,), (side_commit, merge))[agreed_by]
    trailers = [f"record 2: {commit[:12]} carries no Task trailer"
                for commit in sorted(lacking) if commit not in agreed]
    reading = deliveries.deliveries_reading(repo, records, agreed)
    assert (reading["refusals"], _walks(reading, (2,))) == (trailers, [sorted(made)])
    assert _neighbours(reading, model)
    passing = dict(second["results"])
    for commit in made:
        second["results"] = {held: result for held, result in passing.items() if held != commit}
        assert deliveries.deliveries_reading(repo, records, agreed)["refusals"] == [
            f"record 2: 1 walked commit(s) have no recorded result: ['{commit[:12]}']", *trailers]


def test_a_walk_of_the_size_of_the_history_over_other_commits_is_no_census(tmp_path):
    """The second delivery read by a walk of as many commits as the history between its pair
    holds, one of them a commit made for the third delivery in the place of the side delivery.
    Counted, the walk and the history are alike; read as sets the walk is refused for the
    commit it misses and for the one it holds that the history does not."""
    model = _model(tmp_path / "chain")
    repo, second = model["repo"], model["deliveries"][1]
    side, stranger = model["created"][2], model["created"][4]
    complete = history.walked_trailers(repo, second["base"], second["head"])
    swapped = {**{commit: trailer for commit, trailer in complete.items() if commit != side}, stranger: "fixture"}
    assert len(swapped) == len(complete)
    assert deliveries.census_refusals(repo, second["base"], second["head"], swapped) == [
        f"the walk misses 1 commit(s) rev-list names: ['{side[:12]}']",
        f"the walk holds 1 commit(s) rev-list does not name: ['{stranger[:12]}']"]


@pytest.mark.parametrize("records", [None, "records", {"pr": 1}], ids=["None", "text", "a dictionary"])
def test_records_that_are_no_list_are_refused_and_read_as_no_record(tmp_path, records):
    """The records given as `None`, as text and as a dictionary are no list of records: each is
    refused as a whole and read as holding no record and no commit. No repository is opened
    for them: none is there to open."""
    assert deliveries.deliveries_reading(tmp_path / "no repository", records) == {
        "readings": [], "commits": 0, "first_parents": 0, "refusals": ["the records are no list"]}


# What takes a field of the record away in `SHAPES`.
REMOVED = object()
UNNAMED = "the record names no delivery: `name` is not a non-empty string"
NO_BASE = "the record gives no base: `base` is not a string"
NO_HEAD = "the record gives no head: `head` is not a string"
NO_RESULTS = "the record holds results that are no dictionary"
NO_RECORD = "the record is no dictionary"
SHAPES = (
    ("no-name", {"name": REMOVED}, [UNNAMED]),
    ("empty-name", {"name": ""}, [UNNAMED]),
    ("name-none", {"name": None}, [UNNAMED]),
    ("name-number", {"name": 5}, [UNNAMED]),
    ("no-base", {"base": REMOVED}, [NO_BASE]),
    ("base-number", {"base": 12}, [NO_BASE]),
    ("no-head", {"head": REMOVED}, [NO_HEAD]),
    ("head-none", {"head": None}, [NO_HEAD]),
    ("results-list", {"results": []}, [NO_RESULTS]),
    ("results-text", {"results": "none"}, [NO_RESULTS]),
    ("base-head-results", {"base": None, "head": 12, "results": []}, [NO_BASE, NO_HEAD, NO_RESULTS]),
    ("record-list", [], [NO_RECORD]),
    ("record-none", None, [NO_RECORD]),
)


def _shaped(record: dict, change) -> object:
    """The record with `change` applied: a dictionary of the fields it names, each set to its
    value or to `REMOVED` to be taken away; anything else is the record as it is."""
    if not isinstance(change, dict):
        return change
    shaped = dict(record)
    for field, value in change.items():
        if value is REMOVED:
            shaped.pop(field)
        else:
            shaped[field] = value
    return shaped


@pytest.mark.parametrize("change, refused", [pytest.param(change, refused, id=name) for name, change, refused in SHAPES])
def test_a_record_of_another_shape_is_refused_by_its_fields_and_indexed_no_further(tmp_path, change, refused):
    """The second record of the chain with its shape broken, each on its own: no name, an empty
    name, a name and a head that are None, a base that is a number, results given as a list and
    as text, no base and no head at once, and a record that is a list or None. Each is refused by
    its position and by each field that fails, and is indexed no further: no commit is resolved
    and no walk is read for it. The first and the third record keep their clean readings."""
    model = _model(tmp_path / "chain")
    repo, (first, second, third) = model["repo"], model["deliveries"]
    reading = deliveries.deliveries_reading(repo, [first, _shaped(second, change), third])
    entry = reading["readings"][1]
    assert (reading["refusals"], entry["refusals"]) == ([f"record 2: {line}" for line in refused], refused)
    assert (entry["base"], entry["head"], entry["walked"], entry["first_parents"]) == (None, None, [], [])
    assert _neighbours(reading, model)


SIDE_KINDS = ("missing", "empty", "outside")
SIDE_LABELS = ("no trailer", "an empty trailer", "a Task line outside the trailer block")
MERGE_KINDS = ("trailered", "missing")
MERGE_LABELS = ("a merge with its own Task trailer", "a merge without one")


@pytest.mark.parametrize("merge", MERGE_KINDS, ids=MERGE_LABELS)
@pytest.mark.parametrize("side", SIDE_KINDS, ids=SIDE_LABELS)
def test_a_side_delivery_without_a_task_trailer_is_refused_by_its_own_line(tmp_path, side, merge):
    """The side delivery that only the second parent of the merge reaches, without a Task
    trailer in each of the three ways a message lacks one, under a merge with its own Task
    trailer and under a merge without one. Each commit lacking a trailer is refused by its own
    line. An agreement over the merge takes the line of the merge away and leaves that of the
    side delivery; an agreement over both takes both away. The side delivery is read and not
    passed over: the walk is whole under every agreement, and the other two deliveries keep
    their clean readings."""
    model = _model(tmp_path / "chain", side=side, merge=merge)
    repo, records, made = model["repo"], model["deliveries"], model["made"][1]
    side_commit, merge_commit = made[1], made[2]
    lacking = [side_commit] + ([] if merge == "trailered" else [merge_commit])
    lines = {commit: commit[:12] + " carries no Task trailer" for commit in lacking}
    for agreed in ((), (merge_commit,), (side_commit, merge_commit)):
        reading = deliveries.deliveries_reading(repo, records, agreed)
        refused = [f"record 2: {lines[commit]}" for commit in sorted(lacking) if commit not in agreed]
        assert (reading["refusals"], _walks(reading, (2,))) == (refused, [sorted(made)]), agreed
        assert _neighbours(reading, model)


MESSAGES = (
    ("one-trailer", "Subject\n\nTask: fixture\n", "fixture"),
    ("no-trailer", "Subject\n", None),
    ("empty-trailer", "Subject\n\nTask:   \n", None),
    ("two-trailers", "Subject\n\nTask: one\nTask: two\n", None),
    ("outside-the-block", "Subject\n\nTask: fixture\n\nA paragraph follows.\n", None),
    ("lower-case-key", "Subject\n\ntask: fixture\n", None),
)


@pytest.mark.parametrize("message, trailer", [pytest.param(message, trailer, id=name) for name, message, trailer in MESSAGES])
def test_a_commit_carries_one_task_trailer_or_none(message, trailer):
    """What the walk reads as the Task trailer of a commit message. One non-empty Task trailer
    in the trailer block is the value. No trailer, an empty one, two of them, a Task line that
    stands before a paragraph and a key of another case each give none, so that a commit with
    such a message is refused as one that carries no Task trailer."""
    assert history.task_trailer(message) == trailer


def test_a_result_that_names_a_commit_outside_the_walk_is_refused_on_its_own(tmp_path):
    """A result recorded under the second delivery for a commit that only the third delivery
    made. Read beside the delivery's own results it is refused for that commit alone. Put in
    the place of the side delivery's result it leaves the two sets of results of one size, and
    is refused twice: for the commit without a result and for the result without a commit. The
    walk and the other two deliveries are read the same."""
    model = _model(tmp_path / "chain")
    repo, records, second = model["repo"], model["deliveries"], model["deliveries"][1]
    made = model["made"][1]
    side_commit, stranger = made[1], model["created"][4]
    passing = dict(second["results"])
    outside = f"record 2: 1 recorded result(s) name no walked commit: ['{stranger[:12]}']"
    second["results"] = {**passing, stranger: {"exit": 0}}
    reading = deliveries.deliveries_reading(repo, records)
    assert (reading["refusals"], _walks(reading, (2,))) == ([outside], [sorted(made)])
    assert _neighbours(reading, model)
    second["results"] = {**{commit: result for commit, result in passing.items() if commit != side_commit},
                         stranger: {"exit": 0}}
    assert deliveries.deliveries_reading(repo, records)["refusals"] == [
        f"record 2: 1 walked commit(s) have no recorded result: ['{side_commit[:12]}']", outside]


# The seventeen recorded deliveries of the order in the order they were delivered: the fifteen
# landing receipts of the task and, beside the repeated delivery of each of the two pull requests
# that were delivered twice, the original one. The order records of them 131 distinct commits, 127
# reached by first-parent walks and four more, each through a second parent of the fourteenth
# delivery.
RECORDED = (
    ("pr 1 original", "2ac6694926aa1d52e6fba0781fef94e1905eb631", "743cc0e0ecb1d9792df362020d1ef05a1a361381"),
    ("pr 2 original", "da27fe577c534e84f5cdaa308fbd920d2cff6e06", "66c546e41460db5fa484d1f7be16c0bfef269c46"),
    ("pr 3 original", "66c546e41460db5fa484d1f7be16c0bfef269c46", "ae67c819cc0cc5c57bcc8aff5c7f3d3e70c6835c"),
    ("pr 4 original", "bbaf91829f5bb50a97c3a5915b1726d29d7be89b", "542908948bab873305dcf5ca0190bf35870fc586"),
    ("pr 5 original", "1f084bdfdc95e65ee327fb5ee94a6a541696986c", "208f377b904f5c224f9278d45f592229d35c4145"),
    ("pr 6 original", "8303301f76b22132e2d59d03e56ed6fee73f6dd5", "b2bec58ea1737d102742dce3d933eb6b675eabac"),
    ("pr 7 original", "5f7b5f92803b9dc3dcb7a28b79c8736b3974fc1a", "9d9940339e4bf41e18a44b641f34f7a812e58f15"),
    ("pr 8 original", "aa08b2a80bb1877555c5577474c75753e89abd97", "c4bf8b7795442735e0f8496041d1001fa9cb5873"),
    ("pr 9 original", "b7357f68e61989373de6e0b93db476e621cdc138", "09f937bfdfaed15d5d8daba72d1067a9c3d2163f"),
    ("pr 10 original", "09f937bfdfaed15d5d8daba72d1067a9c3d2163f", "d39dae8c3f5940203aa80160c60acd4da68db0eb"),
    ("pr 11 original", "7402f8b6ae6f616f48413d22abe522d4e59b771f", "4ff88e76dd36f67512b354d8a60aa3be603ecdba"),
    ("pr 12 original", "58c7788778b5b2d151dd8bcf3496ed2033c55a82", "465b983cfe2dd0c4e825790d66ec7f7c86d5ee68"),
    ("pr 13 original", "2da1b55f648969cd63d2c11cc9fa3a4f282ab987", "05cee9eea28af0532c061c5bee162ba9655f3cf1"),
    ("pr 14 original", "55245b0301e2fb83667abce9153433e63e636463", "32ad9bd40b484600f9bfd1c6ced05ad66079ff4a"),
    ("pr 15 original", "b1fdd9e8551ca5cfffcea879641921c6a5d3d1ca", "d6caaba934c922bc67d883eb743f5c50eb7efcc8"),
    ("pr 9 correction", "9c2c7b6df1e756a954cc17009bd72e0536e9e7bf", "b1d0c8f005a026ff326ead640e0ed48ccacf3458"),
    ("pr 11 correction", "74758b25eaec4747161ec5f79417733d7c9de689", "07b8ade729c03ed2d80145e8b3920700324af602"),
)
# The three merges the agreement admits and the records, numbered from 1, that hold them: one in
# the repeated delivery of the eleventh pull request, two in the fourteenth record.
THREE_MERGES = ("07b8ade729c03ed2d80145e8b3920700324af602", "4febe7ad20c4551bef2e12492c761a18f14e7454",
                "b85a466511cc0459e07e894a695b4ab62fd5ae57")
HELD_IN = {17: THREE_MERGES[:1], 14: THREE_MERGES[1:]}


def _listed(repo: Path, *words, feed: "str | None" = None) -> list:
    """What Git lists for `repo`, one word a line, read by the test itself and never through the
    reader: in an environment no Git key of the run's directs, with no replacement ref and no
    graft file standing in for a commit, as the reader reads. `feed` is the text Git reads."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update({"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull,
                "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    listed = subprocess.run(["git", "-C", str(repo), *words], capture_output=True, text=True, check=True, env=env,
                             input=feed)
    return listed.stdout.splitlines()


def _unheld_history(repo: Path, pairs: tuple) -> "str | None":
    """None when `repo` is itself a complete repository that holds every commit the pairs of
    `pairs` name; else why it is not, each read by the test's own Git before the reader is
    asked. A tree copied without its `.git` is a copy: the history of a repository around such
    a tree is not the history of this tree and is not read in its place. A shallow
    repository, a commit it does not hold and a command of Git that fails are each named as
    that, never as a copy and never as a reading."""
    if not (repo / ".git").exists():
        return "the tree carries no .git: it is a copy without the history of the deliveries"
    try:
        if _listed(repo, "rev-parse", "--is-shallow-repository") != ["false"]:
            return "the repository is shallow"
        commits = sorted({commit for pair in pairs for commit in pair[1:]})
        # A commit Git does not hold is named `missing` by Git itself and is no failed command.
        named = _listed(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                        feed="".join(f"{commit}^{{commit}}\n" for commit in commits))
        for commit, found in zip(commits, named, strict=True):
            if found != f"{commit} commit":
                return f"the repository holds no commit named {commit}"
    except subprocess.CalledProcessError as error:
        return f"git {error.cmd[3]} failed: {error.stderr.strip()}"
    return None


def test_a_tree_without_the_history_is_named_by_git_and_never_read_as_a_copy(tmp_path):
    """A tree without `.git` is a copy and is named as one. A repository that holds none of
    the commits is named for the first commit it lacks, by Git's own answer and not through
    the reader, which is asked nothing."""
    copied, empty = tmp_path / "copy", tmp_path / "empty"
    copied.mkdir()
    empty.mkdir()
    history.git_read(empty, "init", "-q")
    held = sorted({commit for pair in RECORDED for commit in pair[1:]})[0]
    assert (_unheld_history(copied, RECORDED), _unheld_history(empty, RECORDED)) == (
        "the tree carries no .git: it is a copy without the history of the deliveries",
        f"the repository holds no commit named {held}")


def test_the_seventeen_recorded_deliveries_are_read_as_the_history_of_this_repository_holds_them():
    """The history of this repository is the delivery tree the order's deliveries landed in. Each
    recorded pair, read by the same reading the mode takes, gives the commits `git rev-list`
    names and no other and the commits of its first-parent walk, both in Git's own order,
    compared list for list with what Git lists here for itself: 131 distinct commits, 127 of
    them reached by first-parent walks and four others, each held by the fourteenth delivery
    alone. No result is recorded for any commit, so no delivery is admitted: each is refused
    for the results its commits lack, and the three merges also for the Task trailer they lack
    until the agreement names them. Whether this tree holds that history is read by the test's
    own Git before the reader is asked, so the reader's answer never decides whether it was
    read: on a tree that holds the history the reader must read it. A tree that does not hold
    it, a copy without `.git`, a shallow repository or one that lacks a commit, is named and
    the test is skipped with that reason, which a run that forbids skips refuses; the refusal
    of a delivery the repository cannot read is the subject of the private repositories above."""
    repo = Path(__file__).resolve().parents[2]
    if unheld := _unheld_history(repo, RECORDED):
        pytest.skip(f"this tree does not hold the history of the seventeen recorded deliveries: {unheld}")
    records = [{"name": name, "base": base, "head": head} for name, base, head in RECORDED]
    reading = deliveries.deliveries_reading(repo, records)
    entries = reading["readings"]
    ranges = [record["base"] + ".." + record["head"] for record in records]
    listed = [_listed(repo, "rev-list", ranged) for ranged in ranges]
    first = [_listed(repo, "rev-list", "--first-parent", ranged) for ranged in ranges]
    assert [entry["walked"] for entry in entries] == listed
    assert [entry["first_parents"] for entry in entries] == first
    walked = [set(commits) for commits in listed]
    reached = [set(commits) for commits in first]
    every, parents = set().union(*walked), set().union(*reached)
    assert (len(every), len(parents), len(every - parents)) == (131, 127, 4)
    assert every - parents == walked[13] - reached[13]
    assert (reading["commits"], reading["first_parents"]) == (131, 127)
    # One merge closes the first-parent walk of its delivery; the other two are among the four
    # commits that only a second parent reaches.
    assert parents & set(THREE_MERGES) == set(THREE_MERGES[:1])
    assert set(THREE_MERGES[1:]) <= every - parents

    def owed_results(position: int) -> str:
        made = walked[position - 1]
        return (f"record {position}: {len(made)} walked commit(s) have no recorded result: "
                f"{[commit[:12] for commit in sorted(made)]}")

    # The seventeenth record holds one merge and the fourteenth the other two: each is refused
    # for the Task trailer of its merge as well, until the agreement names the merge. With the
    # agreement every record is refused for its results alone, one line for each, in order.
    expected = [line for position in range(1, len(records) + 1)
                for line in (owed_results(position),
                             *(f"record {position}: {commit[:12]} carries no Task trailer"
                               for commit in sorted(HELD_IN.get(position, ()))))]
    assert reading["refusals"] == expected
    assert deliveries.deliveries_reading(repo, records, THREE_MERGES)["refusals"] == [
        owed_results(position) for position in range(1, len(records) + 1)]
