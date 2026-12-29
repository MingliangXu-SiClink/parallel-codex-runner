from __future__ import annotations

import collections
import os
from pathlib import Path
from typing import BinaryIO, Generic, Hashable, TypeVar


K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class LruCache(Generic[K, V]):
    def __init__(self, capacity: int) -> None:
        self.capacity = max(1, int(capacity))
        self._values: collections.OrderedDict[K, V] = collections.OrderedDict()

    def get(self, key: K) -> V | None:
        value = self._values.get(key)
        if value is not None:
            self._values.move_to_end(key)
        return value

    def put(self, key: K, value: V) -> None:
        self._values[key] = value
        self._values.move_to_end(key)
        while len(self._values) > self.capacity:
            self._values.popitem(last=False)

    def clear(self) -> None:
        self._values.clear()


def file_version(info: os.stat_result) -> tuple[int, ...]:
    # ctime also changes after same-length edits followed by restoring mtime.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def is_current_file(stream: BinaryIO, path: Path, before: os.stat_result) -> bool:
    # A writer may replace the directory entry while our descriptor stays valid.
    return file_version(before) == file_version(os.fstat(stream.fileno())) == file_version(path.stat())


def file_fingerprint(path: str | Path | None) -> tuple[str, int, int, int, int, int]:
    if not path:
        return "", 0, 0, 0, 0, 0
    value = Path(path).expanduser()
    try:
        stat = value.stat()
    except OSError:
        return str(value), 0, 0, 0, 0, 0
    # A restored timestamp and equal byte count do not identify the same file.
    # This in-memory key must be as strict as the native-history disk cache.
    return (str(value.resolve()), stat.st_dev, stat.st_ino,
            stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
