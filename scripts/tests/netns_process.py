"""Start a process in a namespace of the user and of the network of Linux.

The suite guards refuse a test that launches a model client by the client's name, so a process that
could reach an external service under another name is held by the network: started through
``run``, a process inherits no network interface and no route, and a connection to any host fails.
Tests use it for every process of the landing tool and of the engine they start.
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys

import pytest

#: The exit code of a child that could not enter the namespace; no command ends on it by accident.
UNSHARE_FAILED = 97


def _enter_namespace() -> None:
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except OSError as exc:
        os.write(2, f"netns_process: the namespace cannot be made: {exc}\n".encode())
        os._exit(UNSHARE_FAILED)


@functools.lru_cache(maxsize=1)
def unavailable_reason() -> str | None:
    """None when the machine gives the namespace; else the error of the call that failed."""
    probe = subprocess.run([sys.executable, "-c", "pass"], preexec_fn=_enter_namespace,
                          capture_output=True, text=True)
    if probe.returncode == 0:
        return None
    return probe.stderr.strip() or f"the child ended on exit code {probe.returncode}"


def require() -> None:
    """Skip the test with a named reason when the namespace cannot be made."""
    reason = unavailable_reason()
    if reason is not None:
        pytest.skip(f"the namespace of the user and of the network cannot be made: {reason}")


def run(args, **kwargs) -> subprocess.CompletedProcess:
    """``subprocess.run`` of one command started inside the namespace."""
    completed = subprocess.run(args, preexec_fn=_enter_namespace, **kwargs)
    if completed.returncode == UNSHARE_FAILED:
        pytest.fail(completed.stderr.strip() if isinstance(completed.stderr, str) else "the namespace could not be made")
    return completed


def run_outside(args, **kwargs) -> subprocess.CompletedProcess:
    """``subprocess.run`` of a command started outside the namespace.

    For the suite of a copy of the tests, which starts each process of the tool and of the engine
    through ``run`` itself. The kernel refuses a second namespace made inside the first, so such
    a suite started through ``run`` would start no process of the tool at all.
    """
    return subprocess.run(args, **kwargs)
