"""Use the same keyword matcher for an outer collection and a standalone one."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from _pytest.mark import KeywordMatcher


def counts(items, keywords):
    root = Path(__file__).resolve().parent
    result = dict.fromkeys(keywords, 0)
    for item in items:
        if not item.path.is_relative_to(root):
            continue
        match = KeywordMatcher.from_item(item)
        for keyword in result:
            result[keyword] += int(match(keyword))
    return result


class Counter:
    def pytest_collection_finish(self, session):
        self.results = counts(session.items, sys.argv[1:])


if __name__ == "__main__":
    counter = Counter()
    code = pytest.main(["scripts/tests", "--collect-only", "-qq", "-p", "no:cacheprovider"], plugins=[counter])
    if code == 0:
        print("KEYWORDS=" + json.dumps(counter.results))
    raise SystemExit(code)
