"""Keeps the most recent log lines in memory for the web page's log view."""

from __future__ import annotations

import collections
import logging
import threading


class RingHandler(logging.Handler):
    def __init__(self, size: int = 600):
        super().__init__()
        self.lines: collections.deque[tuple[int, str]] = collections.deque(maxlen=size)
        self._n = 0
        self._lock2 = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            return
        with self._lock2:
            self._n += 1
            self.lines.append((self._n, line))

    def preload(self, path, lines: int = 200) -> None:
        """Show the end of the previous log file too (history across restarts)."""
        for line in tail(path, lines):
            self._n += 1
            self.lines.append((self._n, line))

    def since(self, after: int = 0) -> tuple[int, list[str]]:
        with self._lock2:
            out = [line for n, line in self.lines if n > after]
            return self._n, out


ring = RingHandler()


def tail(path, lines: int = 100) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 200 * lines))
            data = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return data[-lines:]
