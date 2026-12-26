"""The method-statement rule: one rule text and one judge for every place a statement of the work stands.

Difficulty removed: the customer side of an order, a question to the user, a stage brief and a stage
description kept slipping in statements of HOW the product is made (a method, a means, a build) in
places where the reader needs the result named in the terms of their own activity, and every reviewer
read the rule differently. Whether a statement says how something is built is meaning, so a model
decides it (K4); a pattern may only pick candidates and never settles a verdict.

The judge is handed one statement and the place it stands in, and answers `method` (a decision on how
to act), `how_built` (a statement of how the product is built), `neither` (the result named in the
terms of the activity, which also covers an acceptance check with its reason) or `could_not_read`. What
a verdict means is fixed per place (`DEFECT_VERDICTS`): a defect where the reader is the customer or a
reader of the product; in place on the executor side (how built) and in a sub-plan (both), which are
the executor's own. `could_not_read` is a defect wherever a statement is judged: a statement nobody
read is not one that passed.

The binding-condition record (a condition the user or the agent sets on the work) and the question kind
`binding_conditions` are exempt by kind and never reach the judge; `binding_exempt` is the one place
that says so. An order in the old form (no customer side) is not judged at all.

Callers reach every seam as `method_statement.<name>` so a control can replace one at its module
attribute.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from . import gates
from . import grounding_judge as GJ
from . import plan as plan_mod

JUDGE_NAME = "method_statement"

METHOD = "method"
HOW_BUILT = "how_built"
NEITHER = "neither"
COULD_NOT_READ = "could_not_read"
VERDICTS = (METHOD, HOW_BUILT, NEITHER, COULD_NOT_READ)

# The whole-text judge (judge_text) reads one text all at once rather than statement by statement: it
# stops on a text that never names its result, on one it could not read and, where a second answer is
# asked (`side_of`), on a passage that answer quotes; every method/how-built remark inside a text that
# still names its result is reported instead of stopping on it.
RESULT_NAMED = "result_named"
NO_RESULT = "no_result"
WHOLE_VERDICTS = (RESULT_NAMED, NO_RESULT, COULD_NOT_READ)

CUSTOMER_SIDE = "customer_side"
EXECUTOR_SIDE = "executor_side"
QUESTION = "question"
BRIEF = "brief"
STAGE_DESCRIPTION = "stage_description"
SUB_PLAN = "sub_plan"
PLACES = (CUSTOMER_SIDE, EXECUTOR_SIDE, QUESTION, BRIEF, STAGE_DESCRIPTION, SUB_PLAN)

DEFECT_VERDICTS = {
    CUSTOMER_SIDE: frozenset({METHOD, HOW_BUILT}),
    EXECUTOR_SIDE: frozenset({METHOD}),
    QUESTION: frozenset({METHOD, HOW_BUILT}),
    BRIEF: frozenset({METHOD, HOW_BUILT}),
    STAGE_DESCRIPTION: frozenset({METHOD, HOW_BUILT}),
    SUB_PLAN: frozenset(),
}

BINDING_CONDITIONS_KIND = "binding_conditions"

RULE_TEXT = (
    "Method-statement rule. A statement of the work is labelled by the terms it is stated in, never by "
    "who said it: a statement of the user's is labelled the same way as one of the agent's. It is NEITHER "
    "only when it is stated in terms of the customer's own activity, is external to the executor's "
    "planned activity, and stays valid whatever the executor chooses (the result the customer needs; an "
    "acceptance check with its reason is the customer's own activity of accepting the result, so it is "
    "neither even when it names a means). Stated in terms of the product's internals (how the product is "
    "made or what it is made of) it is a HOW-BUILT statement. Stated in terms of the executor's process "
    "or means (a decision on how to act: which approach, which steps, which instrument to choose) it is "
    "a METHOD. Where a statement stands "
    "decides what its verdict means: on the customer side of an order, in a question to the user, in a "
    "stage brief and in a stage description, both a method and a how-built statement are defects (name "
    "the product as the result the parent needs; what the parent requires of the build is set as a "
    "binding condition beside the text, which is not read as method); on the executor side of an order a "
    "method is a defect and a how-built statement is in place; in a sub-plan (means, method, procedure) "
    "both are in place, the method there being the executor's own. Three cases are read the same way "
    "in every place. A part named as the object the work is to change, or as the material the work is "
    "given, is on the product's side and is not a way of working: naming it is not a METHOD. A "
    "restriction the work must respect (what must stay unchanged, what must not be used) is a binding "
    "condition, not a METHOD. A thing the task itself is to build is told apart from an existing part "
    "the order refers to: how the new thing is to be made is a HOW-BUILT statement, while naming an "
    "existing part the work concerns is not. A statement you cannot read is reported as "
    "could-not-read, never passed."
)

# The rule the whole-text judge (judge_text) reads. A first wording in the general terms the
# instructions use; the measure on real texts tunes this text and nothing else.
WHOLE_RULE_TEXT = (
    "Whole-text rule. The result is named when the text says what must hold in the customer's own "
    "activity so that it can be checked without knowing how it is made. A text that describes only a "
    "way of working or the product's inner build in the place of the result does not name it. Nor does "
    "a text that only points at a command or a check to pass (such as `the verify command exits 0`) "
    "without saying what must then be there: the result is named as the thing to obtain, described so "
    "that a reader knows what is built or what will hold. The customer's side of an order is stated "
    "only in the language of the customer's own activity and situation: the executor's means, a way of "
    "working and the product's build may stand in an order only as named binding conditions, never "
    "on that side. A statement about the build that can be said in the customer's language, and an "
    "acceptance check with its reason, are not such passages. A place "
    "is a passage that prescribes to the executor a method (how to act: which approach, which steps, "
    "which instrument) or the product's build (how it is made or what it is made of) otherwise than as "
    "a binding condition; each place is reported as a remark with its quote. A prohibition the work "
    "must respect, a description of what already exists and the work is given, and an acceptance check "
    "with its reason are not places."
)

_NOT_DIRECTIONS = (
    "Not such directions: given material and sources, what already exists, prohibitions, named "
    "constraints, the environment the work runs in, acceptance checks, that a finding must be obtained, "
    "even in a stage of its own, because a decision rests on it, what makes a record in the result "
    "trustworthy as evidence (its source, and that it was fixed before it was read), a whole test or "
    "record moved or copied unchanged to another named place, and naming what will exist or run after "
    "the work, even in a named file. These stay directions even when they are put as a result, unless "
    "the text, or a condition given beside it, sets them as a named binding condition: dividing, merging "
    "or rebuilding existing code, moving parts of it between files, prescribing how the work is cut into "
    "stages, slices or commits, and the steps by which a finding is obtained."
)
STAGE_SIDE_READING = (
    "Directions to the executor (stage review): the title, place and result of a stage may name the "
    "part the work concerns. A direction which places of existing code to change, how to split or "
    "rebuild them, or which steps to take stops the stage even when its result is named, whatever the "
    "rule above says of the statement by itself. " + _NOT_DIRECTIONS + " A method or how-built statement "
    "that is no such direction may be noted, but does not stop a stage whose result is named."
)

TYPE_ENTRY_READING = (
    "Type-entry reading (order review): read the order's type entry against its recorded search. A "
    "listed result that should have counted as the type is a concern; so is a named resolving record "
    "that is not in fact the type. An explicit `no recorded type found` entry beside a recorded search "
    "that lists a matching record is a concern. Report each as a review concern, not as a verdict on a "
    "pattern."
)

_PROMPT = (
    "You judge one statement of the work against a rule. Answer with one JSON object "
    '{{"verdict": "method" | "how_built" | "neither" | "could_not_read", "reason": "<one sentence>"}} '
    "and nothing else.\n\n{rule}\n\nThe statement stands in the place `{place}`.\n\n"
    "Statement:\n{text}\n"
)

# The largest site of the confirmed sets is about 18300 characters; a longer one is cut at its end.
SITE_MAX_CHARS = 20000
_SITE_BLOCK = (
    "The text around the statement where it stands, given only as its context and not to be judged:\n"
    "<<<\n{site}\n>>>\n\n"
)
_STAGE_LABEL = re.compile(r"^stage (\d+) ")

_WHOLE_PROMPT = (
    "You judge one whole text of the work against a rule, reading it all at once rather than statement "
    'by statement. Answer with one JSON object {{"verdict": "result_named" | "no_result" | '
    '"could_not_read", "reason": "<one sentence>", "remarks": [{{"quote": "<a short quote copied '
    'verbatim from the text>", "verdict": "method" | "how_built", "reason": "<one sentence>"}}]}} and '
    "nothing else. `no_result` is for a text that, by the rule below, does not name the result it "
    "wants; a text that names its result even while a lesser part of it also reads as a method or a "
    "how-built statement is `result_named`, and that part is a remark instead. Report the remarks "
    "under either verdict. "
    "`could_not_read` is for a text you cannot read at all.\n\n{rule}\n\n{side_block}The text stands in "
    "the place `{place}`.\n\n{conditions_block}{site_block}Text:\n{text}\n"
)


@dataclass(frozen=True)
class _Side:
    """The fields of a text the whole-text judge gives a second answer about, and how a stop on that
    answer reads. `forms` are the alternative sets of field names; the first with a filled field is
    the one asked about. `apart`: the verdict is read by a request that does not hold this question,
    since a question asked beside the verdict can move it."""
    block: str
    forms: tuple
    stopped: str
    advice: str
    elsewhere: str
    apart: bool = False


_SIDE_BLOCK = (
    "The fields {labels} of the text are the customer's side of an order. Give a second answer, "
    'separate from the verdict, as one more field of the JSON object: "customer_side": {{"free": true '
    '| false, "quotes": ["<a passage copied verbatim from one of those fields>"]}}. `free` is false '
    "when any of those fields prescribes the executor's means, a way of working or the product's "
    "build, which the rule lets an order hold only as a named binding condition; quote every such "
    "passage. A side that names its result may still not be free, and the other way round.\n\n"
)
_STAGE_SIDE_BLOCK = (
    "The fields {labels} of the text state what the parent requires of the executor's work. Give a second "
    'answer, separate from the verdict, as one more field of the JSON object: "customer_side": {{"free": '
    'true | false, "quotes": ["<a passage copied verbatim from one of those fields>"]}}. `free` is false '
    "when a requirement in any of those fields directs the executor which places of existing code to "
    "change, how to split or rebuild them, or which steps to take; quote every such passage. "
    + _NOT_DIRECTIONS + " What is no direction may still be a remark of the first answer. A text that names "
    "its result may still not be free, and the other way round.\n\n"
)
SIDE_NOT_FREE = "side_not_free"

_ORDER_SIDE = _Side(
    block=_SIDE_BLOCK,
    forms=(("customer side step", "customer side missing", "customer side product"),
           ("goal", "done_criterion")),
    stopped="its customer's side prescribes the executor's means, a way of working or the product's build",
    advice="state the requirement in the language of the customer's own activity, or move the means, "
           "the way of working or the build into a named binding condition",
    elsewhere="quoted against the customer's side, found outside that side's fields")
_STAGE_SIDE = _Side(
    block=_STAGE_SIDE_BLOCK,
    forms=(("title", "place", "result"), ("brief",)),
    stopped="it directs the executor which existing code to change, how to split or rebuild it, or which "
            "steps to take",
    advice="name the result and leave the way to it to the executor's sub-plan, or set a real constraint "
           "as a named binding condition",
    elsewhere="quoted as a direction to the executor, found outside the fields that state the requirement",
    apart=True)
_SIDES = {CUSTOMER_SIDE: _ORDER_SIDE, BRIEF: _STAGE_SIDE, STAGE_DESCRIPTION: _STAGE_SIDE}


def side_of(place: str, fields: dict) -> dict:
    """The fields of a text at `place` the second answer is asked about, label to text: of a new-form
    order its step, what is missing and its product; of an old-form order (only the measure reads
    one) its goal and its done criterion; of a stage's brief or description its title, place and
    result; of a free brief its whole text. Empty at every other place, where none is asked."""
    for form in _SIDES[place].forms if place in _SIDES else ():
        named = {label: body for name in form for label, body in fields.items()
                 if _STAGE_LABEL.sub("", label) == name and (body or "").strip()}
        if named:
            return named
    return {}


_CONDITIONS_BLOCK = (
    "Conditions kept beside the text, given only as context and never judged as part of it:\n"
    "<<<\n{conditions}\n>>>\n\n"
)


@dataclass(frozen=True)
class Statement:
    label: str
    place: str
    text: str


@dataclass(frozen=True)
class Finding:
    label: str
    place: str
    verdict: str
    reason: str


@dataclass(frozen=True)
class Remark:
    """A method or how-built statement judge_text found inside a whole text, or a passage its second
    answer quoted from outside the fields it was asked about: a report beside the verdict. A remark
    itself never stops (`is_defect`/`defect_line` are for a `Finding`); the second answer stops by its
    own finding, on a quote code found in one of those fields (`side_of`)."""
    label: str
    place: str
    verdict: str
    quote: str
    reason: str


def binding_exempt() -> bool:
    """Whether the binding-condition record and the `binding_conditions` question kind stay out of the
    judge's hands. One seam, so a control can plant the defect of reading them."""
    return True


def default_runner():
    """The runner a call with none injected uses: the live host-model runner."""
    from . import advisor

    return advisor.subprocess_runner


def parse_reply(text: str) -> dict:
    obj = GJ._reply_object(text)
    verdict = obj.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict {verdict!r} is not one of {', '.join(VERDICTS)}")
    return {"verdict": verdict, "reason": str(obj.get("reason", ""))}


def defect_row(place: str) -> list[str]:
    """What a verdict means at `place`: the verdicts that are defects there. Two places with the same row
    read a statement the same way, so one verdict serves both."""
    return sorted(DEFECT_VERDICTS.get(place, frozenset()))


def inputs_text(text: str, place: str, site: str = "") -> str:
    """Everything a stored verdict rests on: the statement, what a verdict means where it stands (the
    defect row, not the place's name), the rule, the prompt wrapper, the judge model and, when there is
    one, the site text with its block. Without a site the inputs are those of a judge that reads none."""
    inputs = {"row": defect_row(place), "text": text, "rule": RULE_TEXT, "prompt": _PROMPT,
              "model": GJ._JUDGE_MODEL}
    if site:
        inputs.update(site=site, site_block=_SITE_BLOCK)
    return json.dumps(inputs, sort_keys=True)


def _prompt(text: str, place: str, site: str) -> str:
    if not site:
        return _PROMPT.format(rule=RULE_TEXT, place=place, text=text)
    head, statement, tail = _PROMPT.rpartition("Statement:\n")
    return (head + _SITE_BLOCK + statement + tail).format(rule=RULE_TEXT, place=place, text=text, site=site)


def judge(text: str, place: str, *, site: str = "", runner=None, cache=None) -> dict:
    """`{"verdict", "reason"}` for one statement in one place, read beside `site`, the text around it
    (cut at `SITE_MAX_CHARS`). A judge that cannot read yields `could_not_read`, a defect, and is not
    cached."""
    site = site[:SITE_MAX_CHARS] if (site or "").strip() else ""
    inputs = inputs_text(text, place, site)
    digest = hashlib.sha256(inputs.encode("utf-8")).hexdigest()
    cached = GJ._cache_read(cache, digest, inputs)
    if cached is not None:
        return {"verdict": cached["verdict"], "reason": cached.get("reason", "")}
    run = runner if runner is not None else default_runner()
    try:
        reply = GJ._ask(JUDGE_NAME, _prompt(text, place, site), run, parse_reply)
    except GJ.JudgeUnavailable as exc:
        return {"verdict": COULD_NOT_READ, "reason": str(exc)}
    if reply["verdict"] != COULD_NOT_READ:
        GJ._cache_write(cache, digest, {"status": "ok", "digest": digest, "inputs": inputs, **reply})
    return reply


_SIDE_ANSWER = "a boolean `free` and a list of strings `quotes`"


def _whole_inputs_text(text: str, place: str, conditions: str, site: str = "", side=None) -> str:
    """Everything a stored whole-text verdict rests on: the judged text, where it stands, the
    conditions read beside it, the rule, the prompt wrapper, the stronger model tier and, where a
    second answer is asked, the fields it is asked about, its question and the form that answer was
    accepted in, so that an answer to another question or in another form is read afresh."""
    inputs = {"whole": True, "text": text, "place": place, "conditions": conditions,
              "rule": WHOLE_RULE_TEXT, "prompt": _WHOLE_PROMPT, "model": GJ._WHOLE_JUDGE_MODEL}
    if site:
        inputs.update(site=site, site_block=_SITE_BLOCK)
    if side:
        inputs.update(side=side, side_block=_SIDES[place].block, side_answer=_SIDE_ANSWER)
    return json.dumps(inputs, sort_keys=True)


def _whole_prompt(text: str, place: str, conditions: str, site: str, side=None) -> str:
    return _WHOLE_PROMPT.format(
        rule=WHOLE_RULE_TEXT, place=place, text=text,
        side_block=_SIDES[place].block.format(labels=", ".join(f"`{label}`" for label in side)) if side else "",
        conditions_block=_CONDITIONS_BLOCK.format(conditions=conditions) if conditions else "",
        site_block=_SITE_BLOCK.format(site=site) if site else "")


def _flat(text: str) -> str:
    return " ".join((text or "").split())


def _side_reading(answer: dict, side: dict, text: str) -> dict:
    """The second answer as code, not the judge, places it: `quotes` are the passages found (white
    space collapsed, a leading field label dropped) inside a named field; `elsewhere` those found only
    in another part of the text; a quote not in the text at all is dropped. The side `stops` only when
    the judge says it is not free and a quote is in a named field; not free with none is `unconfirmed`."""
    found, elsewhere = [], []
    for quote in filter(None, map(_flat, answer["quotes"])):
        fields = [label for label, body in side.items()
                  if _flat(quote.removeprefix(label + ":")) in _flat(body) and _flat(quote.removeprefix(label + ":"))]
        if fields:
            found.append({"field": fields[0], "quote": quote})
        elif quote in _flat(text):
            elsewhere.append(quote)
    not_free = not answer["free"]
    return {"free": answer["free"], "stops": not_free and bool(found), "unconfirmed": not_free and not found,
            "quotes": found, "elsewhere": elsewhere}


def _parse_side_reply(text: str) -> dict:
    """`_parse_whole_reply` where the second answer was asked: a reply without it, or with one not in
    the `_SIDE_ANSWER` form, is unreadable."""
    reply = _parse_whole_reply(text)
    answer = GJ._reply_object(text).get("customer_side")
    answer = answer if isinstance(answer, dict) else {}
    free, quotes = answer.get("free"), answer.get("quotes")
    if not (isinstance(free, bool) and isinstance(quotes, list) and all(isinstance(q, str) for q in quotes)):
        raise ValueError(f"no `customer_side` answer with {_SIDE_ANSWER}")
    return {**reply, "side": {"free": free, "quotes": quotes}}


def _parse_whole_reply(text: str) -> dict:
    obj = GJ._reply_object(text)
    verdict = obj.get("verdict")
    if verdict not in WHOLE_VERDICTS:
        raise ValueError(f"verdict {verdict!r} is not one of {', '.join(WHOLE_VERDICTS)}")
    remarks_in = obj.get("remarks") if obj.get("remarks") is not None else []
    if not isinstance(remarks_in, list):
        raise ValueError(f"remarks {remarks_in!r} is not a list")
    remarks = []
    for r in remarks_in:
        if not isinstance(r, dict):
            raise ValueError(f"remark {r!r} is not an object")
        rverdict = r.get("verdict")
        if rverdict not in (METHOD, HOW_BUILT):
            raise ValueError(f"remark verdict {rverdict!r} is not one of {METHOD}, {HOW_BUILT}")
        remarks.append({"quote": str(r.get("quote", "")), "verdict": rverdict,
                         "reason": str(r.get("reason", ""))})
    return {"verdict": verdict, "reason": str(obj.get("reason", "")), "remarks": remarks}


def _verified_remarks(remarks: list, text: str) -> list:
    """Only the remarks whose quote is actually in the judged text, compared after collapsing
    whitespace: a claimed quote that is not there is dropped, never trusted."""
    flat = " ".join(text.split())
    return [r for r in remarks if (r.get("quote") or "").strip() and " ".join(r["quote"].split()) in flat]


def judge_text(text: str, place: str, *, conditions: str = "", site: str = "", side=None, runner=None,
               cache=None) -> dict:
    """The verdict on a whole text, read all at once rather than statement by statement:
    `{"verdict", "reason", "remarks", "unverified", "side"}`. `verdict` is `result_named` unless the
    text, taken as a whole, never names its result (`no_result`) or the judge could not read it
    (`could_not_read`, a defect wherever a statement is judged and never cached). `remarks` holds every
    method/how-built statement found inside a text that still names its result: a report beside the
    verdict, not a second stop. `conditions` is read beside the text as context and never judged as part
    of it, the same as `site`. A remark whose quote is not actually in the text is dropped, and
    `unverified` counts those of the reading the verdict comes from. Read on a tier stronger than the
    per-statement judge (`judge`), and cached by the digest of every input the verdict rests on.
    `side` (`side_of`) names the fields a second answer is asked about: only then is it asked, and
    `side` in the result is its `_side_reading` (None where it was not asked); a reply without the
    answer it was asked for is `could_not_read`. Where that answer is asked `apart`, a first request
    reads the text without its question, and only a text whose result that request finds named is put
    to a second one, of which nothing but the second answer is kept."""
    def read(side):
        return _read_text(text, place, conditions=conditions, site=site, side=side, runner=runner, cache=cache)

    if most_calls(place, side) == 1:
        return read(side)
    first = read(None)
    if first["verdict"] != RESULT_NAMED:
        return first
    second = read(side)
    return second if second["verdict"] == COULD_NOT_READ else {**first, "side": second["side"]}


def most_calls(place: str, side) -> int:
    """The most model calls one `judge_text` with this `side` can make."""
    return 2 if side and _SIDES[place].apart else 1


def _read_text(text: str, place: str, *, conditions: str, site: str, side, runner, cache) -> dict:
    """One request of `judge_text`, or its stored reading."""
    site = site[:SITE_MAX_CHARS] if (site or "").strip() else ""
    inputs = _whole_inputs_text(text, place, conditions, site, side)
    digest = hashlib.sha256(inputs.encode("utf-8")).hexdigest()
    cached = GJ._cache_read(cache, digest, inputs)
    if cached is not None:
        return {"verdict": cached["verdict"], "reason": cached.get("reason", ""), "side": cached.get("side"),
                "remarks": cached.get("remarks", []), "unverified": cached.get("unverified", 0)}
    run = runner if runner is not None else default_runner()
    try:
        reply = GJ._ask(JUDGE_NAME, _whole_prompt(text, place, conditions, site, side), run,
                        _parse_side_reply if side else _parse_whole_reply, model=GJ._WHOLE_JUDGE_MODEL)
    except GJ.JudgeUnavailable as exc:
        reply = {"verdict": COULD_NOT_READ, "reason": str(exc)}
    if reply["verdict"] == COULD_NOT_READ:
        return {"verdict": COULD_NOT_READ, "reason": reply["reason"], "remarks": [], "unverified": 0, "side": None}
    kept = _verified_remarks(reply["remarks"], text)
    reply = {**reply, "remarks": kept, "unverified": len(reply["remarks"]) - len(kept),
             "side": _side_reading(reply["side"], side, text) if side else None}
    GJ._cache_write(cache, digest, {"status": "ok", "digest": digest, "inputs": inputs, **reply})
    return reply


def is_defect(verdict: str, place: str) -> bool:
    if verdict == COULD_NOT_READ:
        return place != SUB_PLAN
    if verdict in (NO_RESULT, SIDE_NOT_FREE):
        return True
    return verdict in DEFECT_VERDICTS.get(place, frozenset())


def _site_key(statement: Statement) -> tuple:
    stage = _STAGE_LABEL.match(statement.label)
    return statement.place, stage.group(1) if stage else None


def findings(statements, *, runner=None, cache=None, stop_on_unread=False) -> list[Finding]:
    """The verdict on every statement that is judged (a blank one and a sub-plan one are not), each read
    beside the other judged statements of its place and, where its label names a stage, of its stage.
    With `stop_on_unread` the list ends at the first statement the judge could not read: a judge that
    did not answer once is not asked again."""
    judged = [s for s in statements if (s.text or "").strip() and s.place != SUB_PLAN]
    out = []
    for i, s in enumerate(judged):
        site = "\n\n".join(o.text for j, o in enumerate(judged) if j != i and _site_key(o) == _site_key(s))
        reply = judge(s.text, s.place, site=site, runner=runner, cache=cache)
        out.append(Finding(s.label, s.place, reply["verdict"], reply["reason"]))
        if stop_on_unread and reply["verdict"] == COULD_NOT_READ:
            break
    return out


def defects(statements, *, runner=None, cache=None, stop_on_unread=False) -> list[Finding]:
    return [f for f in findings(statements, runner=runner, cache=cache, stop_on_unread=stop_on_unread)
            if is_defect(f.verdict, f.place)]


def cache_dir():
    """Where the production sites keep a read verdict, by the digest of `inputs_text`: the same statement
    read the same way, by the same prompt and model, is judged once."""
    return GJ.agentctl_dir() / "method-statement-cache"


def site_defects(statements, *, runner=None, stop_on_unread=False) -> list[Finding]:
    """The defects in `statements`, as every production site asks for them: judged through the digest
    cache, `runner` being the method judge's own (the live host-model runner when none)."""
    return defects(statements, runner=runner, cache=cache_dir(), stop_on_unread=stop_on_unread)


def whole_site_findings(label: str, place: str, text: str, *, conditions: str = "", side=None,
                        runner=None, cache=None) -> tuple[list[Finding], list[Remark]]:
    """judge_text on `text` at `place`: `(findings, remarks)`. One finding when the text, read as a
    whole, never names its result or could not be read; where `side` (`side_of`) names fields, a second,
    separate one (`SIDE_NOT_FREE`) when the judge says they are not free and code finds its quote in one
    of them. `remarks` reports every method/how-built statement found inside a text that does name its
    result, and a quote of the second answer found only elsewhere in the text. Empty `text` is not
    judged."""
    if not (text or "").strip():
        return [], []
    reply = judge_text(text, place, conditions=conditions, side=side, runner=runner, cache=cache)
    found, remarks, answer = [], [], reply.get("side") or {}
    if reply["verdict"] != RESULT_NAMED:
        found.append(Finding(label, place, reply["verdict"], reply["reason"]))
    else:
        remarks = [Remark(label, place, r["verdict"], r["quote"], r["reason"]) for r in reply["remarks"]]
    if answer.get("stops"):
        found.append(Finding(label, place, SIDE_NOT_FREE,
                             "; ".join(f'{q["field"]}: "{q["quote"]}"' for q in answer["quotes"])))
    remarks += [Remark(label, place, SIDE_NOT_FREE, quote, "") for quote in answer.get("elsewhere", [])]
    return found, remarks


def site_whole_findings(label: str, place: str, text: str, *, conditions: str = "", side=None,
                        runner=None) -> tuple[list[Finding], list[Remark]]:
    """`whole_site_findings`, as every production site asks for it: judged through the digest cache."""
    return whole_site_findings(label, place, text, conditions=conditions, side=side, runner=runner,
                               cache=cache_dir())


_UNREAD_ADVICE = {
    CUSTOMER_SIDE: "repeat the order review",
    EXECUTOR_SIDE: "repeat the order review or the executor revision",
    QUESTION: "raise the question again",
    BRIEF: "repeat the dispatch",
    STAGE_DESCRIPTION: "repeat the plan review",
}
_NAME_THE_RESULT = "name the result in the terms of the activity, and put a requirement on the build in a binding condition"
_METHOD_ADVICE = {
    CUSTOMER_SIDE: "how the work is done is the executor's to decide; state the result the customer needs instead",
    QUESTION: "how the work is done is the executor's to decide; ask about the result in the customer's terms",
    EXECUTOR_SIDE: "a method belongs to the executor's sub-plan (means, method, procedure), not to this side",
    BRIEF: "a method belongs to the stage's sub-plan (means, method, procedure); name the result here",
    STAGE_DESCRIPTION: "a method belongs to the stage's sub-plan (means, method, procedure); name the result here",
}


def _advice(finding: Finding) -> str:
    if finding.verdict == COULD_NOT_READ:
        return f"the judge did not answer; {_UNREAD_ADVICE.get(finding.place, 'repeat the review')}"
    if finding.verdict == METHOD:
        return _METHOD_ADVICE.get(finding.place, _NAME_THE_RESULT)
    if finding.verdict == SIDE_NOT_FREE:
        return _SIDES[finding.place].advice
    return _NAME_THE_RESULT


def defect_line(finding: Finding) -> str:
    if finding.verdict == COULD_NOT_READ:
        what = "the method-statement judge could not read it"
    elif finding.verdict == NO_RESULT:
        what = "it never names the result"
    elif finding.verdict == METHOD:
        what = "it states a method"
    elif finding.verdict == SIDE_NOT_FREE:
        what = _SIDES[finding.place].stopped
    else:
        what = "it states how the product is built"
    where = finding.place.replace("_", " ")
    return (f"{finding.label} ({where}): {what}" + (f" — {finding.reason}" if finding.reason else "")
            + f"; {_advice(finding)}")


def remark_line(remark: Remark) -> str:
    """One line reporting a `Remark`: a method or how-built statement judge_text found inside a text
    that still names its result, beside the verdict rather than a stop."""
    what = "it states a method" if remark.verdict == METHOD else "it states how the product is built"
    if remark.verdict == SIDE_NOT_FREE:
        what = _SIDES[remark.place].elsewhere
    where = remark.place.replace("_", " ")
    quote = f' — "{remark.quote}"' if remark.quote else ""
    reason = f" — {remark.reason}" if remark.reason else ""
    return f"{remark.label} ({where}): {what}{quote}{reason}"


# --- the statements of each place ------------------------------------------------------------------


def order_statements(order, condition_decisions=()) -> list[Statement]:
    """The text of a new-form order: its customer side and its executor side, and nothing kept beside
    it (method ideas, means conditions, the planning budget). An old-form order has none. A binding
    condition reads as the root level's `condition_decisions` leave it (`gates.current_condition_text`)."""
    if not plan_mod.is_two_sided(order):
        return []
    side = order.customer_side
    out = [Statement(f"customer side {name}", CUSTOMER_SIDE, getattr(side, name))
           for name in ("step", "missing", "product")]
    executor = order.executor_side
    if executor is not None:
        out.append(Statement("executor side specifics", EXECUTOR_SIDE, executor.specifics))
    for r in order.requirements:
        out.append(Statement(f"requirement {r.id}", EXECUTOR_SIDE, f"{r.text}\n{r.derivation}".strip()))
    for p in order.proposals:
        out.append(Statement(f"proposal {p.id}", EXECUTOR_SIDE, f"{p.text}\n{p.critique}".strip()))
    for c in order.constraints:
        out.append(Statement(f"constraint {c.id}", EXECUTOR_SIDE, c.text))
    if not binding_exempt():
        for b in order.binding_conditions:
            text, _ = gates.current_condition_text({"id": b.id, "text": b.text}, condition_decisions)
            out.append(Statement(f"binding condition {b.id}", CUSTOMER_SIDE,
                                 f"{text}\n{b.objection_text}".strip()))
    return out


def question_statements(text: str, kind: str, order, *, sourced: bool = False) -> list[Statement]:
    """The question to the user as a statement; the `binding_conditions` kind is exempt. `order` is the
    session's own and `sourced` says the session has an order draft or a plan: a session with neither is
    judged, one with either is judged only when that order is in the new form."""
    if sourced and not plan_mod.is_two_sided(order):
        return []
    if kind == BINDING_CONDITIONS_KIND and binding_exempt():
        return []
    return [Statement("question", QUESTION, text)]


def stage_statements(stage, place: str) -> list[Statement]:
    """The prose of a stage description, labelled by field: every prose field of the stage, `place`
    among them, and never the sub-plan (means, method, procedure, conditions on means), which is the
    executor's own record. The binding conditions the stage carries beside it are read as statements
    only when `binding_exempt` is lifted."""
    fields = (
        ("title", stage.title),
        ("place", stage.place),
        ("result", stage.subject.result),
        ("material", stage.subject.material),
        ("invariants", stage.subject.invariants),
        ("knowledge", stage.knowledge),
        ("preconditions", stage.preconditions),
        ("done criterion", stage.criterion.done_criterion),
        ("observation", stage.criterion.observation),
    )
    out = [Statement(f"stage {stage.index} {name}", place, text or "") for name, text in fields]
    if not binding_exempt():
        for b in stage.binding_conditions:
            out.append(Statement(f"stage {stage.index} binding condition {b['id']}", place, b["text"]))
    return out


def description_statements(doc, stage_index: int) -> list[Statement]:
    """The stage description of `stage_index`, at the place stage_description. Empty for a plan on an
    order in the old form, which is not judged."""
    if not plan_mod.is_two_sided(doc.meta.order):
        return []
    stage = next((s for s in doc.stages if s.index == stage_index), None)
    return [] if stage is None else stage_statements(stage, STAGE_DESCRIPTION)


def brief_statements(doc, stage_index: int) -> list[Statement]:
    """The brief's own text: the stage's prose fields, never its binding conditions."""
    if not plan_mod.is_two_sided(doc.meta.order):
        return []
    stage = next((s for s in doc.stages if s.index == stage_index), None)
    return [] if stage is None else stage_statements(stage, BRIEF)


def plan_statements(doc, stages=None) -> list[Statement]:
    """Every stage description of a new-form plan (all stages, or those in `stages`)."""
    out = []
    for stage in doc.stages:
        if stages is None or stage.index in stages:
            out.extend(description_statements(doc, stage.index))
    return out


# --- the whole text of each place, for judge_text ---------------------------------------------------


def _join_statements_text(statements: list[Statement]) -> str:
    """One whole text for judge_text, joined from statements' own text, each labelled by its field so
    the judge can place what it finds; a blank statement contributes nothing."""
    parts = [f"{s.label}: {s.text}" for s in statements if (s.text or "").strip()]
    return "\n\n".join(parts)


def customer_side_whole_statements(order, condition_decisions=()) -> list[Statement]:
    """The fields of the text judge_text reads for the customer side of a new-form order: its step,
    what is missing and its product, then its criterion type and every acceptance check with its kind,
    text and reason — how the product is accepted is part of whether the result can be checked. The
    binding conditions are not among them (`order_conditions_text` hands them over beside the text)
    unless `binding_exempt` is lifted. An old-form order has none."""
    if not plan_mod.is_two_sided(order):
        return []
    out = [s for s in order_statements(order, condition_decisions) if s.place == CUSTOMER_SIDE]
    side = order.customer_side
    out.append(Statement("customer side criterion type", CUSTOMER_SIDE, side.criterion_type))
    for check in side.checks:
        lines = [f"kind: {check.kind}", f"text: {check.text}"]
        if (check.reason or "").strip():
            lines.append(f"reason: {check.reason}")
        out.append(Statement(f"acceptance check {check.id}", CUSTOMER_SIDE, "\n".join(lines)))
    return out


def order_whole_text(order, condition_decisions=()) -> str:
    """The customer side of a new-form order, joined into one whole text for judge_text. An old-form
    order has none."""
    return _join_statements_text(customer_side_whole_statements(order, condition_decisions))


def conditions_text(texts) -> str:
    """Binding conditions as judge_text reads them beside a text: one block, blank ones left out."""
    return "\n\n".join(t.strip() for t in texts if (t or "").strip())


def order_conditions_text(order, condition_decisions=()) -> str:
    """The binding conditions of a new-form order, each as the root level's `condition_decisions`
    leave it and with its objection: what judge_text is given beside the customer side, never in it."""
    if not plan_mod.is_two_sided(order):
        return ""
    return conditions_text(
        f"{gates.current_condition_text({'id': b.id, 'text': b.text}, condition_decisions)[0]}\n"
        f"{b.objection_text}" for b in order.binding_conditions)


def stage_conditions_text(doc, stage_index: int) -> str:
    """The binding conditions the stage `stage_index` carries beside its description and its brief."""
    stage = next((s for s in doc.stages if s.index == stage_index), None)
    return "" if stage is None else conditions_text(b.get("text", "") for b in stage.binding_conditions)


def _stage_whole_text(doc, stage_index: int, place: str) -> str:
    """A stage's prose fields at `place` (brief or stage_description), joined into one whole text for
    judge_text. Empty for a missing stage or a plan on an order in the old form, which is not judged."""
    if not plan_mod.is_two_sided(doc.meta.order):
        return ""
    stage = next((s for s in doc.stages if s.index == stage_index), None)
    return "" if stage is None else _join_statements_text(stage_statements(stage, place))


def description_whole_text(doc, stage_index: int) -> str:
    return _stage_whole_text(doc, stage_index, STAGE_DESCRIPTION)


def brief_whole_text(doc, stage_index: int) -> str:
    return _stage_whole_text(doc, stage_index, BRIEF)
