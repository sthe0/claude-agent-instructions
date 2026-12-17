"""Non-blocking leases shared by manual archive and incremental collection commands."""
import contextlib
import fcntl
import os


@contextlib.contextmanager
def lease(path):
    """The owner is the open descriptor, so death releases the lock."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def lock(path):
    with lease(path) as fd:
        yield fd is not None
