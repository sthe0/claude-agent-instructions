"""Bodies and blinds for the published-text form pickers (writer_rules.find_form_candidates).

Shared by test_writer_rules.py and form_picker_control.py, so the fixture the unit tests pin
is the fixture the negative control blinds. No test functions live here.

Every body is lexically silent: ``find_candidates`` returns [] on it, so a judge call or a
nomination attributable to these bodies is attributable to a form picker alone.
"""
from __future__ import annotations

from lib import writer_rules as wr

FORM_MIN = wr.FORM_MIN_BODY_CHARS + 500
ESTIMATE_ANSWER_HEADING = "## 6. Capacity estimate"
ESTIMATE_ANSWER_MIN_POSITION = 0.6

_SUBJECTS = (
    "The migration team", "The review group", "The release owner", "The storage service",
    "The scheduler", "The ingest pipeline", "The maintenance window", "The rollout plan",
    "The monitoring stack", "The platform group", "The audit trail", "The capacity model",
)
_PREDICATES = (
    "keeps its configuration next to the code so that a change is reviewed with the code it affects",
    "reports its progress in plain sentences, and each report names what changed since the last one",
    "was moved to the new layout last quarter, which removed a long chain of manual hand-offs",
    "reads its inputs from one place and writes its outputs to another, so a failed run is easy to repeat",
    "relies on a small set of checks that run before every change reaches the shared environment",
    "was described in the design note, and the note explains why the simpler alternative was set aside",
    "records every decision with a reason, which lets a new member of the group follow the history",
    "still depends on a manual step, and the group agreed to replace that step before the next release",
)


def _prose_line(i: int) -> str:
    return f"{_SUBJECTS[i % len(_SUBJECTS)]} {_PREDICATES[(i * 5 + i // len(_SUBJECTS)) % len(_PREDICATES)]}."


def prose_lines(start: int, count: int) -> list[str]:
    return [_prose_line(start + k) for k in range(count)]


def _paragraph(start: int, count: int) -> str:
    return " ".join(prose_lines(start, count))


def _join_long(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def long_prose_line(i: int) -> str:
    return _paragraph(i * 12, 12)


def assemble(tail: list[str]) -> str:
    """A body whose lead is the shortest run of prose lines that reaches the tail offset.

    The offset is FORM_TAIL_START * (lead + tail), so the lead has to hold
    FORM_TAIL_START / (1 - FORM_TAIL_START) of the tail; stopping at the first lead that does
    leaves every lead line starting before the offset and every tail line starting at or after
    it. The result must clear FORM_MIN on its own: padding the lead further would pull tail
    lines into it, so the caller makes the tail long enough instead.
    """
    tail_chars = len(_join_long(tail))
    lead: list[str] = []
    k = 0
    while len(_join_long(lead)) * (1 - wr.FORM_TAIL_START) < tail_chars * wr.FORM_TAIL_START:
        lead.append(_paragraph(k * 3, 3))
        k += 1
    body = _join_long(lead + tail)
    assert len(body) >= FORM_MIN, len(body)
    return body


def _telegraphic_tail() -> list[str]:
    rows = [f"| stage {n} | {10 + 7 * n} | {_PREDICATES[n % len(_PREDICATES)][:60]} |" for n in range(20)]
    table = ["| Stage | Value | Note |", "|---|---|---|"] + rows
    items = [f"- {_SUBJECTS[n % len(_SUBJECTS)]} {_PREDICATES[(n + 3) % len(_PREDICATES)][:70]}" for n in range(20)]
    prose = [_paragraph(100 + 2 * n, 2) for n in range(20)]
    # each kind alone stays at or below FORM_TAIL_SHARE; together they exceed it
    return items[:10] + prose[:10] + table + items[10:] + prose[10:]


def _build_telegraphic() -> str:
    return assemble(_telegraphic_tail())


def _build_estimate() -> str:
    # eight sections; the asked-for figures sit in section 6, past 60 percent of the characters
    lead = [
        "# Capacity report",
        "",
        "## 1. Where the migration stands",
        "",
        _paragraph(0, 3) + " So far **120 GB processed so far** and **3 hours of copying behind us** are the intermediate figures.",
        "",
    ]
    middle: list[str] = []
    for n, size in ((2, 6), (3, 6), (4, 6), (5, 6)):
        middle += [f"## {n}. Background {n}", "", _paragraph(n * 10, size), ""]
    answer = [
        ESTIMATE_ANSWER_HEADING,
        "",
        "The copy needs between 40 GB and 55 GB of free memory on each of 8 cores.",
        "The first pass takes about 6 hours, and the second pass takes between 2 hours and 3 hours.",
        "Storage grows by 12% per day, which is 30 GB per day at the current rate of 250 rows per second.",
        "A run of 14 days costs between 900 $ and 1200 $ at a price of 3 $ per hour of compute.",
        "The final table holds about 4 TB, or 90 000 000 rows, split across 16 shards.",
        "",
    ]
    tail = [
        "## 7. Risks",
        "",
        _paragraph(70, 3),
        "",
        "## 8. Next steps",
        "",
        _paragraph(80, 3),
        "",
    ]
    head = "\n".join(lead + middle) + "\n"
    # grow the middle sections until the answer heading starts past 60 percent of the characters
    pad = 0
    while True:
        text = head + "\n".join(answer + tail) + "\n"
        if text.index(ESTIMATE_ANSWER_HEADING) / len(text) > ESTIMATE_ANSWER_MIN_POSITION and len(text) >= FORM_MIN:
            return text
        pad += 1
        head += _paragraph(200 + pad * 3, 3) + "\n\n"


def _build_prose() -> str:
    lines: list[str] = []
    k = 0
    while len("\n".join(lines)) < FORM_MIN:
        lines.append(_paragraph(k * 3, 3))
        lines.append("")
        k += 1
    return "\n".join(lines) + "\n"


# The grounding pair mirrors the incident that produced the picker: a long report
# whose figures sit in prose with no link or command near them, and its fixed
# twin where every block of figures is followed by a check line with a link.
# Sentences avoid unit words right after digits and avoid links in the findings,
# so the estimate picker stays silent and the only nomination is the grounding one.
_GROUNDING_SENTENCES = (
    "The router accepted {a} calls per second at the weekly peak of {c}, against the {b} average.",
    "The executor answered within {a} to {b} seconds, so one slot turns over about {c} times per minute.",
    "The pool held {a} of {b} slots busy on average, the weekly maximum was {c}.",
    "The journal grew to {a}, with the admission threshold at {b}.",
    "The cache reused {a} of {b} stored decisions over the week.",
    "Quota use reached {a} of {b} points before the weekend.",
    "The service opened {a} connections against the user limit of {b}.",
    "Errors stayed at {a} per second while accepted traffic ran at {b}.",
    "Storage climbed by {a} across the week and now sits at {b}.",
    "The pod held {a} vCPU and {b} GiB of memory throughout the run.",
)
_GROUNDING_NUMBERS = (
    ("0.034", "1.6", "2"),
    ("0.122", "13", "60"),
    ("9", "100", "448"),
    ("29.6", "8.6", "71"),
    ("15", "7.7", "128"),
    ("200", "1.47", "2.5"),
    ("0.16", "0.029", "5"),
    ("30", "69", "80"),
    ("418", "349", "402"),
    ("12", "77", "900"),
)
_GROUNDING_CHECK = ("*Check:* the [chart for this block](https://example.invalid/chart) "
                    "confirms the three figures above.")
_GROUNDING_SOURCES = [
    "## Sources",
    "",
    "The [project dashboard](https://example.invalid/dash) and the command below "
    "reproduce the figures above:",
    "",
    "```bash",
    "metrics-client values demo --selectors name=demo_requests",
    "```",
    "",
]


def _grounding_tail(with_checks: bool) -> list[str]:
    lines = ["## Findings", ""]
    for cycle in range(7):
        for i, template in enumerate(_GROUNDING_SENTENCES):
            a, b, c = _GROUNDING_NUMBERS[(i + cycle * 3) % len(_GROUNDING_NUMBERS)]
            lines.append(template.format(a=a, b=b, c=c))
            if (i + 1) % 3 == 0:
                lines.append("")
                if with_checks:
                    lines.append(_GROUNDING_CHECK)
                    lines.append("")
    return lines + _GROUNDING_SOURCES


def _build_grounding() -> str:
    return assemble(_grounding_tail(with_checks=False))


def _build_grounded() -> str:
    return assemble(_grounding_tail(with_checks=True))


# The record pair mirrors the text that drew rule say-16: a titled record whose title
# section runs through several paragraphs before any figure, and a long record whose
# prose repeats the numbers of the table right above it. The opening fixture carries no
# digit and no table. Both keep their few figure lines under the estimate and grounding
# thresholds and their tables in the lead with a unit in every numeric header, so the
# tail, header, estimate and grounding pickers stay silent on them.
_RECORD_TITLE = "# Comparison of two cache stores"
_RECORD_LEAD = (
    "The second store carries the measured load on one host of the smallest class, so the "
    "comparison can run on it without asking for more resources."
)
_RECORD_ROWS = (
    "| First | 12 | 34 | 56 |",
    "| Second | 78 | 90 | 11 |",
    "| Third | 21 | 43 | 65 |",
)
# prose lines two lines below their row (row, blank line, prose) that repeat two of its numbers
_RECORD_RESTATING = {
    0: "The first variant answered within 12 ms and held 34 GB of memory.",
    2: "The third variant answered within 21 ms and held 43 GB of memory.",
}
# two lines below its row too, but it holds a figure that row does not
_RECORD_DERIVATION = "Both answers together come to 96 ms, a figure that no row of the table holds."


def _record_sections(count: int, start: int) -> list[str]:
    lines: list[str] = []
    for n, letter in enumerate("ABCDEFGHIJ"[:count]):
        lines += [f"## Part {letter}", "", _paragraph(start + n * 9, 9), ""]
    return lines


def _build_record_opening(paragraphs: int, sections: int = 5) -> str:
    lead = [_RECORD_TITLE, ""]
    for k in range(paragraphs):
        lead += [_paragraph(k * 9, 9), ""]
    return "\n".join(lead + _record_sections(sections, 100)) + "\n"


def _build_untitled_opening() -> str:
    # the paragraphs that precede a record's first heading are not its opening: only the
    # first paragraph is
    lead = [_RECORD_LEAD, ""]
    for k in range(4):
        lead += [_paragraph(k * 9, 9), ""]
    return "\n".join(lead + [_RECORD_TITLE, ""] + _record_sections(7, 100)) + "\n"


def _build_record_body(restating: bool) -> str:
    lead = [_RECORD_TITLE, "", _RECORD_LEAD, "", "## Resources", "",
            "| Variant | Wait, ms | Memory, GB | Keys, count |", "|---|---|---|---|"]
    if restating:
        lead += [_RECORD_ROWS[0], "", _RECORD_RESTATING[0],
                 _RECORD_ROWS[1], "", _RECORD_DERIVATION,
                 _RECORD_ROWS[2], "", _RECORD_RESTATING[2], ""]
    else:
        lead += list(_RECORD_ROWS) + ["", _RECORD_DERIVATION, ""]
    # nine prose sections push the body past RECORD_MIN_BODY_CHARS with every table in the lead
    return "\n".join(lead + _record_sections(9, 200)) + "\n"


TELEGRAPHIC_BODY = _build_telegraphic()
ESTIMATE_BODY = _build_estimate()
PROSE_BODY = _build_prose()
GROUNDING_BODY = _build_grounding()
GROUNDED_BODY = _build_grounded()
RECORD_OPENING_BODY = _build_record_opening(4)
RECORD_BODY_BODY = _build_record_body(True)
COMPACT_RECORD_BODY = _build_record_body(False)
ONE_PARAGRAPH_OPENING_BODY = _build_record_opening(1, 7)
UNTITLED_OPENING_BODY = _build_untitled_opening()


def _always_true(*_args, **_kwargs) -> bool:
    return True


def _never(*_args, **_kwargs) -> bool:
    return False


# blind name -> (writer_rules attribute, replacement, target pickers). Each target is the
# picker that must go silent on its fixture once the attribute is rebound.
PICKER_FIXTURE = {
    "_tail_candidates": "TELEGRAPHIC_BODY",
    "_header_candidates": "TELEGRAPHIC_BODY",
    "_estimate_candidates": "ESTIMATE_BODY",
    "_grounding_candidates": "GROUNDING_BODY",
    "_record_opening_candidates": "RECORD_OPENING_BODY",
    "_record_body_candidates": "RECORD_BODY_BODY",
}
FORM_BLINDS: dict[str, tuple[str, object, tuple[str, ...]]] = {
    "length": ("FORM_MIN_BODY_CHARS", 10**9,
               ("_tail_candidates", "_header_candidates", "_estimate_candidates", "_grounding_candidates",
                "_record_opening_candidates", "_record_body_candidates")),
    "tail-start": ("FORM_TAIL_START", 1.01, ("_tail_candidates",)),
    "estimate-tail-start": ("FORM_TAIL_START", 1.01, ("_estimate_candidates",)),
    "share": ("FORM_TAIL_SHARE", 1.01, ("_tail_candidates",)),
    "table-row": ("_is_table_row", _never, ("_tail_candidates", "_header_candidates", "_record_body_candidates")),
    "list-item": ("_is_list_item", _never, ("_tail_candidates",)),
    "header-marker": ("_header_has_marker", _always_true, ("_header_candidates",)),
    "numeric-cell": ("_is_numeric_cell", _never, ("_header_candidates",)),
    "estimate-count": ("ESTIMATE_MIN_UNIT_NUMBERS", 10**9, ("_estimate_candidates",)),
    "estimate-lead": ("_lead_has_table_row", _always_true, ("_estimate_candidates",)),
    "grounding-count": ("GROUNDING_MIN_UNGROUNDED", 10**9, ("_grounding_candidates",)),
    "grounding-window": ("GROUNDING_WINDOW_LINES", 10**6, ("_grounding_candidates",)),
    "record-opening-chars": ("RECORD_MAX_OPENING_CHARS", 10**9, ("_record_opening_candidates",)),
    "record-opening-blocks": ("RECORD_MIN_OPENING_BLOCKS", 10**9, ("_record_opening_candidates",)),
    "heading-marker": ("_is_heading", _never, ("_record_opening_candidates",)),
    "record-body-chars": ("RECORD_MIN_BODY_CHARS", 10**9, ("_record_body_candidates",)),
    "record-window": ("RESTATEMENT_WINDOW_LINES", 1, ("_record_body_candidates",)),
    "record-numbers": ("RESTATEMENT_MIN_NUMBERS", 10**9, ("_record_body_candidates",)),
}
