"""Bounded SQL previews and full JSON export from temporary result blocks."""

import json
import os
import pickle
import tempfile
import threading
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import indent
from typing import Any, BinaryIO

from config import MAX_ROWS_LIMIT, RESULT_PAGE_SIZE
from utils import get_result_column_types

Row = tuple[Any, ...]


@dataclass(frozen=True)
class QueryPreview:
    column_names: tuple[str, ...]
    column_types: dict[str, str]
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class StoredQueryResult:
    preview: QueryPreview
    row_count: int
    _overflow: BinaryIO | None = field(default=None, repr=False)
    _read_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _rows(self):
        yield from self.preview.rows
        if self._overflow is None:
            return

        # Only this process writes or reads the anonymous spill file. Export jobs
        # keep their result alive, including if its tab runs another query.
        with self._read_lock:
            self._overflow.seek(0)
            remaining = self.row_count - len(self.preview.rows)
            while remaining:
                block = pickle.load(self._overflow)
                yield from zip(*block, strict=True)
                remaining -= len(block[0])

    def export_json(self, destination: str) -> None:
        """Write the complete result and replace the destination once it succeeds."""
        target = Path(destination)
        temporary = None
        rows = self._rows()
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=target.parent, delete=False
            ) as output:
                temporary = Path(output.name)
                output.write("[")
                separator = "\n"
                for row in rows:
                    record = {
                        column: value.decode("utf-8", errors="replace")
                        if isinstance(value, bytes)
                        else value
                        for column, value in zip(
                            self.preview.column_names, row, strict=True
                        )
                    }
                    encoded = json.dumps(
                        record, indent=2, ensure_ascii=False, default=str
                    )
                    output.write(separator + indent(encoded, "  "))
                    separator = ",\n"
                output.write("\n]\n" if self.row_count else "]\n")
            os.replace(temporary, target)
        finally:
            rows.close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def collect_query_result(result, on_first_page, check_current) -> StoredQueryResult:
    """Publish the first page promptly and keep at most the preview in memory."""
    column_names = tuple(result.column_names)
    column_types = get_result_column_types(result)
    if not column_names:
        result.close()
        return StoredQueryResult(QueryPreview(column_names, column_types, ()), 0)

    # The driver returns already-materialized rows for some commands and its
    # own special queries. Native SELECTs have a streaming response source.
    if result.source is None:
        blocks = nullcontext((tuple(zip(*result.result_rows, strict=True)),))
    else:
        blocks = result.column_block_stream

    preview_rows = []
    row_count = 0
    first_page_sent = False
    overflow = None
    try:
        with blocks as stream:
            for block in stream:
                check_current()
                if not block or not len(block[0]):
                    continue
                block_rows = len(block[0])
                keep = min(MAX_ROWS_LIMIT - len(preview_rows), block_rows)
                if keep:
                    preview_rows.extend(
                        zip(*(column[:keep] for column in block), strict=True)
                    )
                if not first_page_sent and len(preview_rows) >= RESULT_PAGE_SIZE:
                    on_first_page(
                        QueryPreview(
                            column_names,
                            column_types,
                            tuple(preview_rows[:RESULT_PAGE_SIZE]),
                        )
                    )
                    first_page_sent = True
                if keep < block_rows:
                    if overflow is None:
                        # The completed result owns this anonymous file through export.
                        overflow = tempfile.TemporaryFile(mode="w+b")  # noqa: SIM115
                    tail = tuple(column[keep:] for column in block) if keep else block
                    pickle.dump(tail, overflow, protocol=pickle.HIGHEST_PROTOCOL)
                row_count += block_rows
        check_current()
        preview = QueryPreview(column_names, column_types, tuple(preview_rows))
        return StoredQueryResult(preview, row_count, overflow)
    except BaseException:
        if overflow is not None:
            overflow.close()
        raise
