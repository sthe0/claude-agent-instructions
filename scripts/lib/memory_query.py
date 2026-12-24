"""Prepare lexical search terms. The original task, grants and ledger input stay intact."""
from __future__ import annotations

import re

from lib import bm25f

# The wrapper labels projected text in spawn-specialist.py:assemble_prompt.
# Strip its labels only at the beginning of a generated prompt. A user quoting
# an arbitrary Markdown heading must still be able to search for its content.
_CHILD_HEADER = re.compile(
    r"\AAGENT_RECURSION_DEPTH=[0-9]+\r?\n\r?\n"
    r"(?:(?P<continuation>## Continue the prior stage — do NOT fork fresh)\r?\n\r?\n"
    r"This stage depends on [^\r\n]*\r?\n\r?\n)?"
    r"## Working plan — (?:topological review unit or pair|stage \d+ brief|summary) "
    r"\([^\r\n]*\)\r?\n\r?\n"
)
_CRITERION = "\n\n## Done criterion for this step\n\n"
_TYPE_SUFFIX = re.compile(r"\s+\*\((?:measurable|acceptance_review)\)\*\s*\Z")


def task_text(prompt: str) -> str:
    matched = _CHILD_HEADER.match(prompt)
    if not matched:
        return prompt
    body, sep, remainder = prompt[matched.end():].replace("\r\n", "\n").partition(_CRITERION)
    # Reserve some space for a potentially short criterion after a very long
    # projected plan. Exclude permission and scope boilerplate from ranking.
    criterion = _TYPE_SUFFIX.sub("", remainder.split("\n\n## ", 1)[0]) if sep else ""
    signal = "continuation worktree " if matched.group("continuation") else ""
    return signal + " ".join(criterion.split()[:10]) + "\n" + body


# These stems add vocabulary to a lexical query, never instructions or decisions.
# Keep literal terms for project-specific matches. Single generic words on their
# own are poor evidence and must not turn a short prompt into a search.
_RU_TERMS = {
    "автосжат": "autocompact threshold",
    "ветк": "branch", "влит": "land merge", "влива": "land merge",
    "возобнов": "resume", "времен": "time", "вывод": "output",
    "гонк": "race races", "диалог": "conversation inline",
    "длител": "long running", "долг": "long running", "дожд": "wait monitor",
    "доступ": "access permissions", "заверш": "completion", "задач": "task job",
    "директори": "directory", "добав": "add", "дополн": "adding",
    "заказ": "order", "запис": "write", "запрет": "denied", "запрещ": "denied",
    "дочерн": "child", "исполнител": "specialist", "конфликт": "conflict",
    "запуст": "spawn", "запуск": "launch", "изменен": "change",
    "изменя": "mutate", "индекс": "index", "каталог": "directory",
    "команд": "command", "комментари": "comment", "коммит": "commit",
    "контекст": "context", "критери": "criterion control", "лист": "leaf",
    "локальн": "local", "маркер": "marker", "меняю": "mutate", "небольш": "small",
    "ограничен": "scope limit", "одновременн": "concurrent", "параллел": "parallel concurrent",
    "одобр": "approval", "ожида": "wait", "опыт": "experience", "отказ": "denied",
    "отсле": "track monitor", "отчет": "report", "памят": "memory",
    "передат": "pass handoff", "передач": "handoff", "переплан": "replan", "план": "plan",
    "порог": "threshold", "последн": "last", "проверит": "check",
    "поправ": "change", "проверк": "check verification", "проверя": "verify verifiable",
    "проверенн": "verified", "рабоч": "working", "разбит": "split",
    "раздел": "split", "разработчик": "developer specialist", "разрешен": "permission",
    "расшир": "expand", "репозитор": "repository", "реценз": "review",
    "сборк": "build job", "сервер": "server", "сжат": "compaction autocompact",
    "слиян": "merge landing", "слит": "merge", "соглас": "agreement approval", "сообщ": "report",
    "слива": "merge landing", "специалист": "specialist", "тикет": "issue ticket",
    "трекер": "tracker issue", "удаленн": "remote",
    "файл": "file tree", "финаль": "final", "чернов": "draft review", "чтен": "read",
    "чита": "read", "шаг": "stage", "этап": "stage",
}

# A prefix would also match "правка", "правило", "дать" and "датчик".
_RU_EXACT = {
    **dict.fromkeys("прав право права праве праву правам правами правах".split(), "permissions access"),
    **dict.fromkeys("дата дат даты дату дате датой датам датами датах".split(), "date"),
}


def query_terms(prompt: str, *, cap: int, minimum: int) -> list[str]:
    literal = list(dict.fromkeys(bm25f.content_tokens(bm25f.tokenize(task_text(prompt)))))
    if len(literal) < minimum or not re.search("[а-яё]", "".join(literal[:cap])):
        return literal[:cap]
    hints = []
    matches = set()
    for word in literal[:cap]:
        word = word.replace("ё", "е")
        terms = _RU_EXACT.get(word)
        if not terms:
            terms = next((value for stem, value in _RU_TERMS.items() if word.startswith(stem)), None)
        if terms and terms not in matches:
            hints.extend(terms.split())
            matches.add(terms)
    if len(matches) < 2:
        return literal[:cap]
    # The cap applies after expansion. Reserve at least half the slots for
    # original terms, and give earlier matches precedence on either side.
    keep = (cap + 1) // 2
    return list(dict.fromkeys(literal[:keep] + hints + literal[keep:]))[:cap]
