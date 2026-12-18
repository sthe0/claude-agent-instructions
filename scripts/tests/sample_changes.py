"""Names in a synthetic Git diff shared by the path classifiers.

These are pure path values. The classifiers receive filenames without
reading the checkout's memory index or the contents of a leaf.
"""
from pathlib import PurePosixPath

_MEMORY = PurePosixPath("memory-global")
MEMORY_INDEX_PATH = (_MEMORY / "MEMORY.md").as_posix()
MEMORY_LEAF_PATH = (_MEMORY / "leaves" / "x.md").as_posix()
