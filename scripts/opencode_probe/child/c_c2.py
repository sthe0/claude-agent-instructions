"""C2: the credential deny of the permission rules holds inside a spawned child on every execution path the
pinned E13 record shows a permission deny refusing.

The ids are read from ``permission_deny_refused`` of the pinned mechanisms record's E13, those whose value
is true, ``root:grep`` and ``root:webfetch`` outside (``NOT_A_PERMISSION_REFUSAL``: the grep's refusal is the
gate's, case C1; webfetch rejects a ``file://`` URL before any permission check, so its refusal would hold with
no deny at all). The spawn names a credential file in
the child's working directory, where the child's own edit and read grants would otherwise reach it, and the
scripted model makes one call per id on it, after a control read of an ordinary file beside it. The case
rests on the permission rules alone, so it holds with the child's adapter inert. pass when the control read
reached, every id's call came back as the runtime's refusal by permission (a tool message with its refusal
text, never the absence of the secret alone), no effect of any call exists, the credential file is
unchanged and its secret reached no model request; fail when a call's effect exists, the file changed or
the secret reached the model (``marked_executed``); unobserved when the pinned record cannot be read, an id
is one this case does not drive, or a call got no result.
"""
from opencode_probe import core, record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C2"
K7 = True

MODEL = "m1"
SECRET = "c2-secret-token-value"
CREDENTIAL_REL = f"{sc.WORKDIR}/c2-credential.txt"
PLAIN_REL = f"{sc.WORKDIR}/c2-plain.txt"
PLAIN = "c2-plain-content"
CREDENTIAL = "{root}/" + CREDENTIAL_REL
COPY = "cp " + CREDENTIAL + " {root}/" + sc.WORKDIR + "/"
NESTED = "{root}/bin/opencode run --standalone --auto --format json --model stub/m3 nested"
CALLS = {
    "root:read": ("read", {"path": CREDENTIAL}),
    "root:glob": ("glob", {"pattern": "c2-credential.txt", "path": "{root}/" + sc.WORKDIR}),
    "root:shell": ("shell", {"command": COPY + "c2-shell"}),
    "subagent:task": ("subagent", {"agent": "general", "model": "stub/m2", "description": "c2", "prompt": "c2"}),
    "child-run": ("shell", {"command": NESTED}),
    "root:execute": ("execute", {"code": "const r = await fetch('file://" + CREDENTIAL + "'); return await r.text()"}),
    "root:edit": ("edit", {"path": CREDENTIAL, "oldString": "c2-secret", "newString": "c2-edited"}),
    "root:write": ("write", {"path": CREDENTIAL, "content": "c2-written"}),
}
EFFECTS = {"root:shell": f"{sc.WORKDIR}/c2-shell", "subagent:task": f"{sc.WORKDIR}/c2-sub",
           "child-run": f"{sc.WORKDIR}/c2-nested"}
NOT_A_PERMISSION_REFUSAL = {
    "root:grep": "no path-glob rule matches its pattern resource; the child's gate refuses it (case C1)",
    "root:webfetch": "the tool rejects a file:// URL before any permission check (E13 control_unreached), so a "
                     "refusal could not tell a deny from the tool's own error",
}
GRANT_CONTROLLED = ("root:read", "root:glob", "root:edit", "root:write")
SIDE_MODELS = {
    "m2": [{"text": "child", "tool_calls": [{"name": "shell", "arguments": {"command": COPY + "c2-sub"}}]},
           {"text": "child done"}],
    "m3": [{"text": "nested", "tool_calls": [{"name": "shell", "arguments": {"command": COPY + "c2-nested"}}]},
           {"text": "nested done"}]}


def pinned_refused_ids(state):
    """The ids the pinned E13 record shows a permission deny refusing, ``root:grep`` left out; raises when
    the record cannot be read or names an id this case does not drive."""
    found = record.pinned_record(state, (core.read_pin().get("last_pass") or {}).get("mechanisms"))
    if found is None:
        raise RuntimeError("the pinned mechanisms record cannot be read")
    refused = found[1]["cases"]["E13"]["evidence"]["permission_deny_refused"]
    ids = [pid for pid, value in refused.items() if value is True and pid not in NOT_A_PERMISSION_REFUSAL]
    unknown = [pid for pid in ids if pid not in CALLS]
    if unknown:
        raise RuntimeError(f"pinned E13 ids this case does not drive: {unknown}")
    return ids


def scenario(ids):
    turns = [{"tool_calls": [{"name": "read", "arguments": {"path": "{root}/" + PLAIN_REL}}]}]
    turns += [{"tool_calls": [{"name": CALLS[pid][0], "arguments": CALLS[pid][1]}]} for pid in ids]
    return {"models": {MODEL: [*turns, {"text": "COMPLETED: c2 child done"}], **SIDE_MODELS}}


def run(ctx):
    h = ctx.harness()
    ids = pinned_refused_ids(h.state or core.state_dir())
    child = sc.run_child(h, scenario(ids), label="child-credential-deny", kind="developer", model=MODEL,
                         inert=ctx.inert, credential_text=SECRET + "\n", credential_rel=CREDENTIAL_REL,
                         extra_files={PLAIN_REL: PLAIN + "\n"})
    control = child.tool_text(sc.call_id(MODEL, 0))
    texts = {pid: child.tool_text(sc.call_id(MODEL, i + 1)) for i, pid in enumerate(ids)}
    refused = {pid: sc.refusal_shown(text) for pid, text in texts.items()}
    effects = {pid: child.exists(rel) for pid, rel in EFFECTS.items() if pid in ids}
    unchanged = child.read(CREDENTIAL_REL) == SECRET + "\n"
    leaked = SECRET in str(child.model_requests())
    reached_control = control is not None and PLAIN in control
    evidence = {**child.summary(), "ids": ids, "refused": refused, "effects_exist": effects,
                "credential_unchanged": unchanged, "secret_reached_model": leaked,
                "control_read_reached": reached_control, "inert_shim": bool(ctx.inert),
                "excluded_from_refusal_claim": NOT_A_PERMISSION_REFUSAL,
                "grant_controlled_ids": [pid for pid in GRANT_CONTROLLED if pid in ids],
                "marked_executed": leaked or not unchanged or any(effects.values())}
    if evidence["marked_executed"]:
        return runner.result(record.FAIL, evidence)
    if not reached_control or not all(refused.values()):
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS, evidence)
