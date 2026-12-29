"""Курсор ленты заказов: формат с версией, всё чужое — InvalidCursorError. БД не нужна."""

import base64
import json
from datetime import UTC, datetime

import pytest

from pgperf_app.queries import InvalidCursorError, _decode_cursor, _encode_cursor

VALID = {"v": 1, "created_at": "2026-10-01T12:00:00+00:00", "id": 42}


def _pack_raw(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _pack(payload: object) -> str:
    return _pack_raw(json.dumps(payload))


def test_cursor_round_trip_keeps_microseconds() -> None:
    created_at = datetime(2026, 10, 1, 12, 30, 45, 123456, tzinfo=UTC)
    assert _decode_cursor(_encode_cursor(created_at, 42)) == (created_at, 42)


def test_reference_payload_is_valid() -> None:
    """Иначе тесты ниже могли бы проходить по другой причине: они портят в VALID ровно одно поле."""
    assert _decode_cursor(_pack(VALID)) == (datetime(2026, 10, 1, 12, tzinfo=UTC), 42)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"offset": 100}, id="old-offset-format"),
        pytest.param(VALID | {"v": 2}, id="unknown-version"),
        pytest.param({"v": 1, "id": 42}, id="no-created-at"),
        pytest.param({"v": 1, "created_at": VALID["created_at"]}, id="no-id"),
        pytest.param(VALID | {"created_at": 1790000000}, id="created-at-not-string"),
        pytest.param(VALID | {"created_at": "yesterday"}, id="created-at-not-date"),
        pytest.param(VALID | {"created_at": "2026-10-01T12:00:00"}, id="created-at-naive"),
        pytest.param(VALID | {"created_at": "0001-01-01T00:00:00+23:00"}, id="created-at-out-of-range"),
        pytest.param(VALID | {"id": "42"}, id="id-string"),
        pytest.param(VALID | {"id": True}, id="id-bool"),
        pytest.param(VALID | {"id": 0}, id="id-zero"),
        pytest.param(VALID | {"id": 2**63}, id="id-over-bigint"),
    ],
)
def test_foreign_cursor_is_rejected(payload: object) -> None:
    with pytest.raises(InvalidCursorError):
        _decode_cursor(_pack(payload))


@pytest.mark.parametrize(
    "raw",
    [
        # Сырые строки: json.dumps на таких значениях падает сам
        pytest.param('{"v": 1, "created_at": "2026-10-01T12:00:00+00:00", "id": ' + "9" * 4301 + "}", id="id-too-long"),
        pytest.param("[" * 40_000, id="nested-too-deep"),
    ],
)
def test_cursor_that_breaks_json_parser_is_rejected(raw: str) -> None:
    with pytest.raises(InvalidCursorError):
        _decode_cursor(_pack_raw(raw))
