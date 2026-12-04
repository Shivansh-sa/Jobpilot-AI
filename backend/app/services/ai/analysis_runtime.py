import asyncio
import weakref

_locks: "weakref.WeakKeyDictionary[object, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)
_running = False


def get_analysis_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _locks[loop] = lock
    return lock


def set_analysis_running(value: bool) -> None:
    global _running
    _running = value


def is_analysis_running() -> bool:
    return _running
