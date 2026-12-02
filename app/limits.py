from __future__ import annotations

import threading
from contextlib import contextmanager
from collections.abc import Iterator


class DocumentAdmissionController:
    """Non-blocking, process-local admission control for whole documents."""

    def __init__(self, concurrency: int):
        self._semaphore = threading.BoundedSemaphore(concurrency)

    def try_acquire(self) -> bool:
        return self._semaphore.acquire(blocking=False)

    def release(self) -> None:
        self._semaphore.release()

    @contextmanager
    def acquire(self) -> Iterator[None]:
        if not self.try_acquire():
            raise RuntimeError("document admission capacity is exhausted")
        try:
            yield
        finally:
            self.release()
