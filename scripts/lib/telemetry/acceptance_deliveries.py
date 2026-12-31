"""The `deliveries` mode of the acceptance command and the contract family the mode runs.

The mode judges the commits the task's recorded deliveries would land. Each recorded pair
resolves to two commits of a complete history, the first an ancestor of the second. The walk
between them reaches every commit by any parent, with no replacement and no path filter, and
must be the exact set `git rev-list` names: never a count. Each commit outside the agreed
exceptions carries one non-empty Task trailer, and the per-commit results of a delivery name the
commits it walked exactly, the agreed merges among them: the agreement excuses a missing trailer
and no missing check. The first-parent order serves the chronology alone; a commit that only a
second parent reaches is read beside the first-parent line it joins.

This version proves these readings on private repositories alone. It reads no landing record,
no delivery tree and no store of per-commit results; a run in which every private reading holds
answers 2 and names each live obligation the mode owes.
"""
from __future__ import annotations

import re
from pathlib import Path

from lib.telemetry import acceptance
from lib.telemetry import acceptance_history as history
from lib.telemetry import acceptance_sources as sources

PROVED, MISSING = acceptance.PROVED, acceptance.MISSING_EVIDENCE
COMMAND = "deliveries"
# The options of the mode's row: the switch that asks for the readings, and the task and the
# last delivery they are read of.
OPTIONS = ("require_agreed_k1", "task", "through_pr")
# The numbers of the order. A run that names another task or another last delivery, asks for
# no reading, or gives a number that is no number asks for other than the order does.
ORDER = {"task": sources.TASK, "through_pr": 16}
RECORDS = "the task's landing records"
RESULTS = "the per-commit results of each delivery"
TREE = "the delivery tree"
# What no run of this version reads, each obligation named by the source that would hold it.
LIVE = {
    RECORDS: "each recorded delivery of the task read as the pair of commits it names: the "
             "repeated delivery of a pull request told from its original, and a receipt that "
             "names a commit the tree does not hold refused for its delivery and read as no other",
    RESULTS: "the check recorded for each commit of every delivery, compared with the commits "
             "the delivery walked as two exact sets, the agreed merges among them",
    TREE: "the history of the delivery tree read through the last delivery of the order: "
          "seventeen recorded deliveries holding 131 distinct commits, 127 of them reached by "
          "first-parent walks and four only through a second parent of the fourteenth delivery",
}


def full_commit(repo: Path, named: str) -> str:
    """The full id of the commit a record names by `named`: a hexadecimal id of four to forty
    digits that is the prefix of exactly one object of the repository, and the id of a commit.
    The digits are read as an object's prefix and never as the name of a ref, though a ref may
    be named by them and point at another commit. A symbolic name, an id another object shares
    a prefix with and an id of another kind of object are each refused by the count of the
    objects that carry the prefix or by the object's kind, and nothing is read in their place."""
    if not re.fullmatch(r"[0-9a-f]{4,40}", named):
        raise acceptance.ContractError(f"{named!r} is no commit id: a record names a commit by its hexadecimal id")
    found = history.git_read(repo, "rev-parse", f"--disambiguate={named}").split()
    if len(found) != 1 or not found[0].startswith(named):
        reason = "no object carries the prefix" if not found else f"the prefix is ambiguous over {len(found)} objects"
        raise acceptance.ContractError(f"{named!r} names no one commit of the repository: {reason}")
    full = found[0]
    kind = history.git_read(repo, "cat-file", "-t", full)
    if kind != "commit":
        raise acceptance.ContractError(f"{named!r} names no commit: the object is a {kind}")
    return full


def census_refusals(repo: Path, base: str, head: str, walked: dict) -> list:
    """Why the commits of `walked` are no complete census of the history between `base` and
    `head`. The walk must hold every commit `git rev-list` names and no other, each compared by
    its id: a walk that leaves commits out is short whatever its size, and a walk of the same
    size over other commits is no census."""
    listed = set(history.git_read(repo, "rev-list", f"{base}..{head}").split())
    missed = sorted(listed - set(walked))
    extra = sorted(set(walked) - listed)
    refusals = []
    if missed:
        names = [commit[:12] for commit in missed]
        refusals.append(f"the walk misses {len(missed)} commit(s) rev-list names: {names}")
    if extra:
        names = [commit[:12] for commit in extra]
        refusals.append(f"the walk holds {len(extra)} commit(s) rev-list does not name: {names}")
    return refusals


def passed(result) -> bool:
    """Whether one recorded result is a passing one: a dictionary whose `exit` is the integer
    0. `False` equals 0 in Python and is no exit code."""
    return isinstance(result, dict) and type(result.get("exit")) is int and result["exit"] == 0


def result_refusals(walked: dict, recorded: dict) -> list:
    """Why a result recorded for a commit of `walked` is no passing result. Every recorded
    result must pass; a commit of the walk without any result is refused by the trailer
    rule's own line. The agreement over a missing Task trailer excuses no result: an agreed
    commit is read by the same rule as any other."""
    failed = sorted(commit for commit in walked if commit in recorded and not passed(recorded[commit]))
    if failed:
        return [f"{len(failed)} walked commit(s) hold a recorded result that is not passing: "
                f"{[commit[:12] for commit in failed]}"]
    return []


def record_refusals(record) -> list:
    """Why `record` is no record of a delivery. A record is a dictionary that holds `name`,
    `base` and `head`, `name` not empty, each a string, and `results`, when it holds them, a
    dictionary. A record of another shape is refused by each field that fails and is
    indexed no further."""
    if not isinstance(record, dict):
        return ["the record is no dictionary"]
    refusals = []
    if not (isinstance(record.get("name"), str) and record["name"]):
        refusals.append("the record names no delivery: `name` is not a non-empty string")
    for field in ("base", "head"):
        if not isinstance(record.get(field), str):
            refusals.append(f"the record gives no {field}: `{field}` is not a string")
    results = record.get("results")
    if results is not None and not isinstance(results, dict):
        refusals.append("the record holds results that are no dictionary")
    return refusals


def delivery_reading(repo: Path, position: int, record: dict, agreed: tuple = ()) -> dict:
    """What the record at `position` reads as in `repo`: the two commits its pair resolves
    to, the commits a complete walk between them holds and those of them a first-parent walk
    reaches, newest first, and the refusals that concern this record alone: a shape that is
    no record, an incomplete census, a commit outside `agreed` without a Task trailer,
    results that do not name the walked commits exactly or that are not passing, and a pair
    that cannot be read. `agreed` excuses a missing Task trailer alone: a commit it names is
    still refused when its result is missing or not passing. A record of another shape is
    refused by its fields and indexed no further; a record that cannot be read, by any command
    that fails on it, is refused for itself. Each hides neither the findings nor the clean
    reading of any other record."""
    reading = {"position": position, "record": record.get("name") if isinstance(record, dict) else None,
               "base": None, "head": None, "walked": [], "first_parents": [], "refusals": []}
    refusals = record_refusals(record)
    if refusals:
        reading["refusals"] = refusals
        return reading
    base, head, recorded = record["base"], record["head"], record.get("results") or {}
    reading.update(base=base, head=head)
    try:
        base, head = full_commit(repo, base), full_commit(repo, head)
        reading.update(base=base, head=head)
        if base == head:
            raise acceptance.ContractError("the base and the head name one commit: the delivery holds no commit")
        if not history.is_ancestor(repo, base, head):
            raise acceptance.ContractError(f"the base {base[:12]} is no ancestor of the head {head[:12]}")
        walked = history.walked_trailers(repo, base, head)
        first = history.git_read(repo, "rev-list", "--first-parent", f"{base}..{head}").split()
        refusals = (census_refusals(repo, base, head, walked) + history.chain_refusals(walked, recorded, agreed)
                    + result_refusals(walked, recorded))
    except acceptance.ContractError as error:
        reading["refusals"] = [f"the delivery cannot be read: {error}"]
        return reading
    reading.update(walked=list(walked), first_parents=first, refusals=refusals)
    return reading


def deliveries_reading(repo: Path, deliveries: "list[dict]", agreed: tuple = ()) -> dict:
    """What the recorded deliveries read as, each on its own and in the order they are
    recorded. The reading holds one entry per record, the number of distinct commits the
    walks hold and the number of those a first-parent walk reaches. Every refusal stands
    under the position of the record it concerns, numbered from 1, so a finding of one
    record hides neither the findings nor the clean reading of any other. The first-parent
    walks keep their order, newest first: read backwards they give the chronology of the
    deliveries."""
    if not isinstance(deliveries, (list, tuple)):
        return {"readings": [], "commits": 0, "first_parents": 0, "refusals": ["the records are no list"]}
    readings = [delivery_reading(repo, position, record, agreed)
                for position, record in enumerate(deliveries, start=1)]
    walked = [set(reading["walked"]) for reading in readings]
    first = [set(reading["first_parents"]) for reading in readings]
    return {"readings": readings,
            "commits": len(set().union(*walked)) if walked else 0,
            "first_parents": len(set().union(*first)) if first else 0,
            "refusals": [f"record {reading['position']}: {line}"
                         for reading in readings for line in reading["refusals"]]}


def _chain(root: Path, merge: str = "trailered", side: str = "trailered") -> dict:
    """A private repository with BASE and three recorded deliveries. The first and the third
    hold one commit each. The second holds a commit, a side delivery that only the second
    parent of its merge reaches, and the merge; `merge` and `side` name the messages of the
    merge and of the side delivery in the history module's tables. `created` lists every
    commit after BASE as it was made, `first_parent` those of them that a first-parent walk
    from the head of the third delivery reaches, and `made` the commits of each delivery.
    The reading is told none of it."""
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    repo.mkdir()
    created, first_parent = [], []

    def commit(message: str, day: int, file: str, on_first: bool = True) -> str:
        (repo / file).write_text(f"{file}\n")
        history.git_read(repo, "add", "-A")
        history.git_read(repo, "commit", "-q", "-m", message, dates=(history.CHAIN_DAY.format(day),) * 2)
        created.append(history.git_read(repo, "rev-parse", "HEAD"))
        if on_first:
            first_parent.append(created[-1])
        return created[-1]

    history.git_read(repo, "init", "-q")
    history.git_read(repo, "commit", "-q", "-m", "BASE", "--allow-empty", dates=(history.CHAIN_DAY.format(1),) * 2)
    base = history.git_read(repo, "rev-parse", "HEAD")
    commit("First\n\nTask: fixture\n", 2, "first.txt")
    second = commit("Second\n\nTask: fixture\n", 3, "second.txt")
    trunk = history.git_read(repo, "branch", "--show-current")
    history.git_read(repo, "checkout", "-q", "-b", "side", second)
    commit(history.SIDE_MESSAGES[side], 4, "side.txt", on_first=False)
    history.git_read(repo, "checkout", "-q", trunk)
    history.git_read(repo, "merge", "--no-ff", "-m", history.MERGE_MESSAGES[merge], "side")
    created.append(history.git_read(repo, "rev-parse", "HEAD"))
    first_parent.append(created[-1])
    commit("Third\n\nTask: fixture\n", 5, "third.txt")
    names = ("the first delivery", "the second delivery", "the third delivery")
    pairs = ((base, created[0]), (created[0], created[3]), (created[3], created[4]))
    deliveries = [{"name": name, "base": low, "head": high} for name, (low, high) in zip(names, pairs)]
    return {"repo": repo, "deliveries": deliveries, "created": created, "first_parent": list(first_parent),
            "made": (created[:1], created[1:4], created[4:])}


def _with_results(model: dict) -> None:
    """Record, for each commit the fixture made for a delivery, a passing result of its own."""
    for delivery, made in zip(model["deliveries"], model["made"], strict=True):
        delivery["results"] = {commit: {"exit": 0} for commit in made}


def delivery_chain_positive(spec) -> dict:
    """A chain of three recorded deliveries, each read with the results recorded for the
    commits made for it. The second holds a merge whose side delivery only its second parent
    reaches; every commit carries its own Task trailer and is admitted. The reading reproduces
    what the fixture made, which it is not told: five distinct commits, four of them on a
    first-parent walk in the order they were made, and for each delivery the commits made for
    it and no other."""
    model = _chain(Path(spec.root) / "delivery-chain")
    _with_results(model)
    reading = deliveries_reading(model["repo"], model["deliveries"])
    refusals = list(reading["refusals"])
    if [sorted(entry["walked"]) for entry in reading["readings"]] != [sorted(made) for made in model["made"]]:
        refusals.append("a delivery's walk is not the set of the commits made for it")
    chronology = [commit for entry in reading["readings"] for commit in reversed(entry["first_parents"])]
    if chronology != model["first_parent"]:
        refusals.append("the first-parent walks do not give the chronology the fixture made")
    made = (len(model["created"]), len(model["first_parent"]))
    if (reading["commits"], reading["first_parents"]) != made:
        refusals.append(f"the chain reads {reading['commits']} distinct and {reading['first_parents']} "
                        f"first-parent commit(s), not {made[0]} and {made[1]}")
    return {"ok": not refusals, "diagnostic": refusals[0] if refusals else None,
            "deliveries": len(reading["readings"]), "commits": reading["commits"],
            "first_parents": reading["first_parents"],
            "second_parent_only": reading["commits"] - reading["first_parents"]}


def _short_census(root: Path) -> dict:
    """The second delivery of the chain read by walks that reach fewer commits than it
    holds: the first parents alone, the commits that changed one file, and the complete
    walk with the side delivery silently left out. Each is refused by the commits it
    misses, although its commits all carry a Task trailer and the results recorded for the
    delivery name the commit it left out. The complete walk is the control and is refused
    by neither reading."""
    fault = "short-census"
    model = _chain(root)
    delivery = model["deliveries"][1]
    repo, base, head = model["repo"], delivery["base"], delivery["head"]
    side = model["created"][2]
    complete = history.walked_trailers(repo, base, head)
    results = {commit: {"exit": 0} for commit in complete}
    listed = history.git_read(repo, "rev-list", f"{base}..{head}").split()
    first = history.git_read(repo, "rev-list", "--first-parent", f"{base}..{head}").split()
    by_file = history.git_read(repo, "rev-list", f"{base}..{head}", "--", "second.txt").split()
    walks = (("a walk over the first parents alone", first),
             ("a walk over the commits that changed one file", by_file),
             ("the complete walk with the side delivery left out", [c for c in complete if c != side]))
    rejected, escaped = [], None
    if census_refusals(repo, base, head, complete) or history.chain_refusals(complete, results):
        escaped = "the control, the complete walk, is refused"
    for label, commits in walks:
        trailers = {commit: complete[commit] for commit in commits}
        missed = sorted(commit for commit in listed if commit not in trailers)
        names = [commit[:12] for commit in missed]
        census = [f"the walk misses {len(missed)} commit(s) rev-list names: {names}"]
        by_results = [f"{len(missed)} recorded result(s) name no walked commit: {names}"]
        if side not in missed or history.chain_refusals(trailers):
            escaped = escaped or f"{label}: it misses the side delivery or refuses a trailer that is present"
        elif (census_refusals(repo, base, head, trailers),
              history.chain_refusals(trailers, results)) != (census, by_results):
            escaped = escaped or f"{label}: it is refused otherwise than by the commits it misses"
        else:
            rejected.append(f"{fault}: {label}: {census[0]}")
    return {"rejected": rejected, "fault": fault, "escaped": escaped}


def _counted_results(root: Path) -> dict:
    """The results of the second delivery with the result of its side delivery given to a
    commit of the third. Counted, the two sets of results differ in nothing, so a reading
    that compared their sizes would admit them. Read as sets they are refused under the
    second delivery alone, for the commit without a result and for the result without a
    commit; the first and the third delivery keep their clean readings."""
    fault = "counted-results"
    model = _chain(root)
    _with_results(model)
    delivery = model["deliveries"][1]
    side, stranger = model["created"][2], model["created"][4]
    results = dict(delivery["results"])
    counted = {**{commit: result for commit, result in results.items() if commit != side}, stranger: {"exit": 0}}
    if len(counted) != len(results):
        return {"rejected": [], "fault": fault, "escaped": "the two sets of results differ in size"}
    delivery["results"] = counted
    found = deliveries_reading(model["repo"], model["deliveries"])["refusals"]
    wanted = [f"1 walked commit(s) have no recorded result: ['{side[:12]}']",
              f"1 recorded result(s) name no walked commit: ['{stranger[:12]}']"]
    if found != [f"record 2: {line}" for line in wanted]:
        return {"rejected": [], "fault": fault, "escaped": f"results of the right size give {found}, not {wanted}"}
    return {"rejected": [f"{fault}: {line}" for line in wanted], "fault": fault, "escaped": None}


def _unchecked_merge(root: Path) -> dict:
    """A merge without a Task trailer that the agreement names by its full id. The
    agreement reaches the trailer alone: with no result recorded for the merge the
    delivery is refused for that result; with the merge's result recorded beside the
    others it is admitted; without the agreement, or under an agreement that names
    another commit, it is refused for the trailer whatever results are recorded."""
    fault = "unchecked-merge"
    model = _chain(root, merge="missing")
    _with_results(model)
    delivery = model["deliveries"][1]
    repo, merge, side = model["repo"], model["deliveries"][1]["head"], model["created"][2]
    results = dict(delivery["results"])
    without = {commit: result for commit, result in results.items() if commit != merge}
    trailer = f"{merge[:12]} carries no Task trailer"
    missing = f"1 walked commit(s) have no recorded result: ['{merge[:12]}']"
    reads = (((merge,), results, []), ((merge,), without, [missing]),
             ((), results, [trailer]), ((side,), results, [trailer]))
    rejected, escaped = [], None
    for agreed, recorded, wanted in reads:
        delivery["results"] = recorded
        found = deliveries_reading(repo, model["deliveries"], agreed)["refusals"]
        if found != [f"record 2: {line}" for line in wanted]:
            escaped = escaped or f"under an agreement naming {agreed}: {found}, not {wanted}"
        else:
            rejected += [f"{fault}: {line}" for line in wanted]
    return {"rejected": rejected, "fault": fault, "escaped": escaped}


def _unreadable_delivery(root: Path) -> dict:
    """The chain with one record changed so that it cannot be read, each change on its
    own: a receipt whose base names a commit the repository does not hold (one digit of
    it differs from the first delivery's head, which is not read in its place), a head
    that is no commit, a pair recorded the other way round, a pair that names one commit
    twice and a name that is no commit id. Each is refused for its delivery alone while the
    other two keep their clean readings. The records as the fixture made them, and a commit
    named by the first eight digits of its id, are the controls and are refused by nothing."""
    fault = "unreadable-delivery"
    model = _chain(root)
    _with_results(model)
    repo, deliveries = model["repo"], model["deliveries"]
    first, second, third = deliveries
    held = first["head"]
    # One digit of the id changed to another: the form of a receipt that names no commit.
    wrong = held[:18] + ("3" if held[18] != "3" else "4") + held[19:]
    tree = history.git_read(repo, "rev-parse", f"{held}^{{tree}}")
    cannot = "the delivery cannot be read: "
    cases = ((1, {**second, "base": wrong}, f"{cannot}{wrong!r} names no one commit"),
             (2, {**third, "head": tree}, f"{cannot}{tree!r} names no commit: the object is a tree"),
             (1, {**second, "base": second["head"], "head": second["base"]},
              f"{cannot}the base {second['head'][:12]} is no ancestor of the head {second['base'][:12]}"),
             (2, {**third, "head": third["base"]}, f"{cannot}the base and the head name one commit"),
             (1, {**second, "base": "HEAD"}, f"{cannot}'HEAD' is no commit id"))
    rejected, escaped = [], None
    clean = deliveries_reading(repo, deliveries)
    short = [record if record is not second else {**second, "base": held[:8]} for record in deliveries]
    by_short = deliveries_reading(repo, short)
    if clean["refusals"] or by_short["refusals"] or [entry["walked"] for entry in by_short["readings"]] != [
            entry["walked"] for entry in clean["readings"]]:
        escaped = "a control is refused: the records as the fixture made them, or a commit named by eight digits"
    for index, changed, prefix in cases:
        records = [changed if position == index else record for position, record in enumerate(deliveries)]
        reading = deliveries_reading(repo, records)
        if (len(reading["refusals"]) == 1 and reading["refusals"][0].startswith(
                f"record {index + 1}: {prefix}") and not reading["readings"][index]["walked"]):
            rejected.append(f"{fault}: {prefix}")
        else:
            escaped = escaped or f"the record changed at {index} gives {reading['refusals']}, not {prefix}"
    return {"rejected": rejected, "fault": fault, "escaped": escaped}


def _failed_result(root: Path) -> dict:
    """A result recorded for a commit of the second delivery that is no passing result, each
    on its own: a failed exit, an empty dictionary, `None` and the exit `False`, which equals
    0 in Python and is no exit code. Each is refused for the commit it is recorded for, for
    a commit that carries its own Task trailer and for the merge the agreement names alike:
    the agreement excuses the trailer and no failed result. The passing results are the
    control and are refused by nothing."""
    fault = "failed-result"
    model = _chain(root, merge="missing")
    _with_results(model)
    repo, delivery = model["repo"], model["deliveries"][1]
    results = dict(delivery["results"])
    agreed = (delivery["head"],)
    rejected, escaped = [], None
    for commit in (model["created"][1], agreed[0]):
        for result in ({"exit": 1}, {}, None, {"exit": False}):
            delivery["results"] = {**results, commit: result}
            found = deliveries_reading(repo, model["deliveries"], agreed)["refusals"]
            wanted = ("record 2: 1 walked commit(s) hold a recorded result that is "
                      f"not passing: ['{commit[:12]}']")
            if found != [wanted]:
                escaped = escaped or f"{result!r} recorded for {commit[:12]} gives {found}, not {wanted}"
            else:
                rejected.append(f"{fault}: {wanted.removeprefix('record 2: ')}")
    delivery["results"] = results
    if deliveries_reading(repo, model["deliveries"], agreed)["refusals"]:
        escaped = escaped or "the control, the passing results, is refused"
    return {"rejected": rejected, "fault": fault, "escaped": escaped}


def _malformed_record(root: Path) -> dict:
    """The second record of the chain with its shape broken, each on its own: no name, no
    base and no head, a name and a head that are None, a base that is a number, results
    given as a list and a record that is no dictionary. Each is refused by its position
    and its field and is indexed no further, while the first and the third record keep
    their clean readings."""
    fault = "malformed-record"
    model = _chain(root)
    _with_results(model)
    repo, deliveries = model["repo"], model["deliveries"]
    second = deliveries[1]
    unnamed = "the record names no delivery: `name` is not a non-empty string"
    no_base = "the record gives no base: `base` is not a string"
    no_head = "the record gives no head: `head` is not a string"
    without = {field: {key: value for key, value in second.items() if key != field}
               for field in ("name", "base", "head")}
    cases = ((without["name"], unnamed), (without["base"], no_base), (without["head"], no_head),
             ({**second, "name": None}, unnamed), ({**second, "head": None}, no_head),
             ({**second, "base": 12}, no_base),
             ({**second, "results": [{"exit": 0}]}, "the record holds results that are no dictionary"),
             ([second], "the record is no dictionary"))
    rejected, escaped = [], None
    for changed, wanted in cases:
        reading = deliveries_reading(repo, [deliveries[0], changed, deliveries[2]])
        neighbours = [entry["walked"] for entry in reading["readings"][::2]]
        if (reading["refusals"] != [f"record 2: {wanted}"] or reading["readings"][1]["walked"]
                or neighbours != [sorted(made) for made in model["made"][::2]]):
            escaped = escaped or f"a record changed to {changed!r} gives {reading['refusals']}, not {wanted}"
        else:
            rejected.append(f"{fault}: {wanted}")
    return {"rejected": rejected, "fault": fault, "escaped": escaped}


_FAULT_READERS = {"short-census": _short_census, "counted-results": _counted_results,
                  "unchecked-merge": _unchecked_merge, "unreadable-delivery": _unreadable_delivery,
                  "failed-result": _failed_result, "malformed-record": _malformed_record}


def delivery_chain_negative(spec, fault: str) -> dict:
    """One fault of the chain, read by the same reading the mode takes. A reading that
    refuses it where it is planted answers its name; a reading that admits it, or that
    refuses a clean record, escapes and is reported as such."""
    if fault not in _FAULT_READERS:
        raise acceptance.ContractError(f"the delivery-chain family knows no fault {fault!r}")
    return _FAULT_READERS[fault](Path(spec.root) / f"delivery-chain-{fault}")


def _option(name: str) -> str:
    return "--" + name.replace("_", "-")


def asked_of(args) -> dict:
    """The options of the mode's row as the parsed command line gives them, an absent one as None."""
    return {name: getattr(args, name, None) for name in OPTIONS}


def option_refusals(asked: dict) -> list:
    """Why the options as given are no reading the order asks for: the readings are
    asked with their switch, and the task and the last delivery are the order's own."""
    refused = [] if asked["require_agreed_k1"] else ["unrecognized options: --require-agreed-k1 is not asked"]
    for name, value in ORDER.items():
        given = asked[name]
        if given is None or (isinstance(given, int) and given <= 0):
            refused.append(f"missing input: {_option(name)} is not given")
        elif given != value:
            refused.append(f"unrecognized option value: {_option(name)} {given} is not the order's {value}")
    return refused


def owed() -> list:
    """What no run of this version of the mode can take: the live evidence the family and
    each source the mode reads owe, and each product function the family names that the
    delivery does not hold."""
    live = [(FAMILY.name, obligation) for obligation in FAMILY.live] + list(LIVE.items())
    rows = [{"mode": COMMAND, "kind": "live evidence", "source": source, "obligation": obligation}
            for source, obligation in live]
    return rows + [{"mode": COMMAND, "kind": "product entry", "source": FAMILY.name, "obligation": reason}
                   for entry in FAMILY.entries for reason in (acceptance.unreached(entry),) if reason]


def deliveries(args) -> "tuple[int, dict]":
    """The mode's exit code and report. The private readings run first, and a run in which
    every one of them holds answers 2 and names what it does not take: no reading of a
    private repository stands in for the records. A value the order gives no meaning is
    refused before any reading is taken."""
    asked = asked_of(args)
    base = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked}
    refused = option_refusals(asked)
    if refused:
        return MISSING, {**base, "ok": False, "refused": refused, "diagnostic": refused[0]}
    owed_rows = owed()
    spec = acceptance.Spec(require_agreed_k1=True, require_positive_and_negative=True)
    code, run = acceptance.run_guarded(spec, FAMILIES)
    report = {**base, **run, "missing_inputs": owed_rows}
    if code == PROVED:
        first = owed_rows[0]
        return MISSING, {**report, "ok": False,
                         "diagnostic": f"missing input: live evidence for {first['source']}: {first['obligation']}"}
    return code, report


# The family is enabled by the switch of its own and by the switch of the authorization chain:
# the contract command of the order carries the latter alone, and the rule it reads over the
# history of the tree is read here over the recorded deliveries.
FAMILY = acceptance.Family(
    "delivery-chain", ("require_agreed_k1", "verify_authorization_chain"), delivery_chain_positive,
    delivery_chain_negative, tuple(_FAULT_READERS),
    ("the recorded deliveries of the task as the delivery tree holds them",),
    entries=("lib.telemetry.acceptance_deliveries.deliveries_reading", "lib.telemetry.acceptance_deliveries.census_refusals",
             "lib.telemetry.acceptance_deliveries.full_commit", "lib.telemetry.acceptance_deliveries.result_refusals",
             "lib.telemetry.acceptance_deliveries.record_refusals", "lib.telemetry.acceptance_history.walked_trailers",
             "lib.telemetry.acceptance_history.chain_refusals"))
FAMILIES = (FAMILY,)
