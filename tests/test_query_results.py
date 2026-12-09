import json
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import query_results


@pytest.fixture(autouse=True)
def preview_limits(monkeypatch):
    monkeypatch.setattr(query_results, "MAX_ROWS_LIMIT", 5)
    monkeypatch.setattr(query_results, "RESULT_PAGE_SIZE", 3)


def response(columns, blocks):
    @contextmanager
    def stream():
        yield blocks

    return SimpleNamespace(
        column_names=columns, source=object(), column_block_stream=stream()
    )


def test_first_page_arrives_before_the_rest_and_export_includes_all_rows(tmp_path):
    published = []
    wide_integer = 2**100

    def blocks():
        yield ((0, 1, 2, 3), (b"\xff", "한글", None, date(2026, 12, 9)))
        assert published[0].rows == ((0, b"\xff"), (1, "한글"), (2, None))
        yield ((4, 5, 6), (Decimal("2.10"), wide_integer, [1, 2]))
        yield ((7, 8), ("eight", "nine"))

    result = query_results.collect_query_result(
        response(("id", "value"), blocks()), published.append, lambda: None
    )
    assert len(published) == 1
    assert len(result.preview.rows) == 5
    assert result.row_count == 9

    destination = tmp_path / "all.json"
    for _ in range(2):
        result.export_json(str(destination))
        rows = json.loads(destination.read_text())
        assert [row["id"] for row in rows] == list(range(9))
        assert [row["value"] for row in rows] == [
            "\ufffd",
            "한글",
            None,
            "2026-12-09",
            "2.10",
            wide_integer,
            [1, 2],
            "eight",
            "nine",
        ]


def test_export_failure_preserves_existing_file(tmp_path):
    result = query_results.collect_query_result(
        response(("value",), iter((([{object(): 1}],),))), Mock(), lambda: None
    )
    destination = tmp_path / "existing.json"
    destination.write_text("previous export")

    with pytest.raises(TypeError, match="keys must be"):
        result.export_json(str(destination))

    assert destination.read_text() == "previous export"
    assert list(tmp_path.iterdir()) == [destination]


def test_late_stream_failure_closes_the_spill_file(monkeypatch):
    temporary_file = query_results.tempfile.TemporaryFile
    files = []

    def open_spill(**kwargs):
        file = temporary_file(**kwargs)
        files.append(file)
        return file

    def blocks():
        yield (tuple(range(6)),)
        raise RuntimeError("late stream failure")

    monkeypatch.setattr(query_results.tempfile, "TemporaryFile", open_spill)
    with pytest.raises(RuntimeError, match="late stream failure"):
        query_results.collect_query_result(
            response(("id",), blocks()), Mock(), lambda: None
        )
    assert len(files) == 1 and files[0].closed
