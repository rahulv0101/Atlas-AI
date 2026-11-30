from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable
from threading import Lock
import copy


def _reverse_lines(path: str | Path, *, chunk_size: int = 64 * 1024, end_offset: int | None = None):
    target = Path(path)
    with target.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = min(handle.tell(), end_offset) if end_offset is not None else handle.tell()
        remainder = b""
        while position > 0:
            read_size = min(max(1024, int(chunk_size)), position)
            position -= read_size
            handle.seek(position)
            lines = (handle.read(read_size) + remainder).splitlines()
            if position > 0:
                remainder = lines.pop(0) if lines else remainder
            for line in reversed(lines):
                if line.strip():
                    yield line


def tail_text_lines(path: str | Path, limit: int) -> list[str]:
    wanted = max(1, int(limit))
    rows: list[str] = []
    try:
        for raw in _reverse_lines(path):
            rows.append(raw.decode("utf-8", errors="replace"))
            if len(rows) >= wanted:
                break
    except FileNotFoundError:
        return []
    rows.reverse()
    return rows


def read_jsonl_tail(
    filepath: str | Path,
    limit: int,
    *,
    event_type_filter: str | None = None,
    matcher: Callable[[dict[str, Any]], bool] | None = None,
    end_offset: int | None = None,
) -> list[dict[str, Any]]:
    """Return the last matching JSON-object records without loading the file.

    Records are returned in their original chronological order. Malformed,
    blank, and non-object JSON lines are ignored.
    """
    wanted = max(1, int(limit))
    wanted_type = str(event_type_filter or "").strip().lower()
    rows: list[dict[str, Any]] = []
    try:
        for raw in _reverse_lines(filepath, end_offset=end_offset):
            try:
                value = json.loads(raw.strip())
            except Exception:
                continue
            if not isinstance(value, dict):
                continue
            row = dict(value)
            if wanted_type and str(row.get("type", "")).strip().lower() != wanted_type:
                continue
            if matcher is not None and not matcher(row):
                continue
            rows.append(row)
            if len(rows) >= wanted:
                break
    except FileNotFoundError:
        return []
    rows.reverse()
    return rows


# Backward-compatible name for migrations already using the extracted helper.
tail_jsonl = read_jsonl_tail


class JsonlTailCache:
    """Bounded tails for an append-only journal, shared by concurrent readers.

    Appends read only new complete lines. Rotation, truncation, same-size
    rewrites and changes at the previous end invalidate the cached tail.
    No evidence is removed from the source journal.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._tails: dict[tuple[str, str], dict[str, Any]] = {}

    def read(self, path: str | Path, limit: int, event_type: str | None = None) -> list[dict[str, Any]]:
        target = Path(path)
        wanted = max(1, int(limit))
        kind = str(event_type or "").strip().lower()
        key = (str(target.resolve()), kind)
        with self._lock:
            try:
                with target.open("rb") as handle:
                    stat = os.fstat(handle.fileno())
                    size = stat.st_size
                    identity = (stat.st_dev, stat.st_ino)
                    prior = self._tails.get(key)
                    reusable = bool(prior and prior["identity"] == identity and prior["limit"] >= wanted)
                    if reusable:
                        offset = prior["offset"]
                        reusable = size >= offset
                        if reusable:
                            handle.seek(max(0, offset - 64))
                            reusable = handle.read(min(64, offset)) == prior["boundary"]
                        if reusable and size == offset:
                            reusable = stat.st_mtime_ns == prior["mtime"]
                    if reusable:
                        rows = list(prior["rows"])
                        handle.seek(prior["offset"])
                        # Pin the same file size throughout this read.
                        while handle.tell() < size:
                            line = handle.readline(size - handle.tell())
                            if not line.endswith(b"\n"):
                                # Preserve the uncached reader's handling of a
                                # valid final record without a newline.
                                reusable = False
                                break
                            try:
                                row = json.loads(line)
                            except (ValueError, UnicodeError):
                                continue
                            if isinstance(row, dict) and (not kind or str(row.get("type", "")).strip().lower() == kind):
                                rows.append(row)
                                rows = rows[-prior["limit"]:]
                    if not reusable:
                        rows = read_jsonl_tail(target, wanted, event_type_filter=kind, end_offset=size)
                    handle.seek(max(0, size - 64))
                    boundary = handle.read(min(64, size))
                    if not size or boundary.endswith(b"\n"):
                        self._tails[key] = {"identity": identity, "offset": size, "mtime": stat.st_mtime_ns,
                                            "boundary": boundary, "limit": prior["limit"] if reusable else wanted,
                                            "rows": rows}
                    else:
                        self._tails.pop(key, None)
                    return copy.deepcopy(rows[-wanted:])
            except FileNotFoundError:
                self._tails.pop(key, None)
                return []
