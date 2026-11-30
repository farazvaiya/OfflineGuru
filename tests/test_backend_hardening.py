"""Backend hardening regressions: bounded TTS, idempotent stats, safe uploads."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

import guru.server.app as server_app
from guru.bilingual import NullBidirectionalTts
from guru.bus import EventBus
from guru.config import load_settings
from guru.education.service import EducationService
from guru.net import NetworkStatus
from guru.pipeline import ClassroomPipeline
from guru.storage import Storage


async def _asgi_request(
    app: Any,
    method: str,
    path: str,
    *,
    query_string: str = "",
    headers: list[tuple[bytes, bytes]] | None = None,
    body_chunks: list[bytes] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Issue a dependency-free ASGI HTTP request and return status plus JSON."""
    chunks = body_chunks or []
    chunk_index = 0
    status = 500
    response_body = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal chunk_index
        if chunk_index >= len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[chunk_index]
        chunk_index += 1
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": chunk_index < len(chunks),
        }

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string.encode("ascii"),
        "root_path": "",
        "headers": headers or [],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
        "state": {},
    }
    await app(scope, receive, send)
    try:
        payload = json.loads(response_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {"raw": response_body.decode("utf-8", errors="replace")}
    return status, payload


def _request(
    app: Any,
    method: str,
    path: str,
    *,
    query_string: str = "",
    headers: list[tuple[bytes, bytes]] | None = None,
    body_chunks: list[bytes] | None = None,
) -> tuple[int, dict[str, Any]]:
    return asyncio.run(
        _asgi_request(
            app,
            method,
            path,
            query_string=query_string,
            headers=headers,
            body_chunks=body_chunks,
        )
    )


@pytest.fixture
def hardened_app(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    settings = load_settings()
    settings.storage.db_path = str(tmp_path / "hardening.db")
    settings.storage.data_dir = str(tmp_path / "data")
    settings.storage.retention_days = 0
    settings.tts.enabled = False
    settings.server.online_probe = False
    settings.education.bilingual_index = False

    monkeypatch.setattr(
        server_app.net,
        "network_status",
        lambda _port, _probe_online=True: NetworkStatus(primary_ip="127.0.0.1"),
    )
    app = server_app.create_app(settings)
    ctx = app.state.ctx
    try:
        yield app
    finally:
        ctx.storage.close()


def test_tts_queue_drops_oldest_without_blocking(
    test_settings: Any,
    temp_storage: Storage,
) -> None:
    pipeline = ClassroomPipeline(
        test_settings,
        EventBus(),
        temp_storage,
        object(),
        object(),
        object(),
    )
    for index in range(pipeline._tts_q.maxsize):
        pipeline._tts_q.put_nowait({"text": f"old-{index}"})

    started = time.monotonic()
    pipeline._enqueue_tts({"text": "newest"})
    elapsed = time.monotonic() - started

    assert elapsed < 0.1
    assert pipeline._tts_q.qsize() == pipeline._tts_q.maxsize
    assert pipeline._tts_q.get_nowait()["text"] == "old-1"
    assert pipeline.stats.tts_queue_drops == 1
    assert pipeline.tts_queue_drops == 1
    assert pipeline.health()["stats"]["tts_queue_drops"] == 1


def test_topic_stats_resubmission_is_idempotent(
    temp_storage: Storage,
    temp_session: dict[str, Any],
) -> None:
    session_id = temp_session["session_id"]
    student = temp_storage.add_student(session_id, "Student")
    fields = {
        "session_id": session_id,
        "quiz_id": "quiz-1",
        "student_id": student["id"],
        "question_id": "question-1",
        "answer": "A",
        "is_correct": True,
        "score": 1.0,
        "topic": "photosynthesis",
    }

    first_id = temp_storage.save_answer(**fields)
    second_id = temp_storage.save_answer(**{**fields, "answer": "A again"})

    assert first_id == second_id
    assert temp_storage.topic_stats(session_id) == [
        {"topic": "photosynthesis", "attempts": 1, "correct": 1}
    ]


def test_answer_resubmission_does_not_inflate_topic_stats(
    test_settings: Any,
    temp_storage: Storage,
    temp_session: dict[str, Any],
) -> None:
    session_id = temp_session["session_id"]
    student = temp_storage.add_student(session_id, "Student")
    temp_storage.upsert_material(
        session_id,
        "quiz",
        {
            "quiz_id": "quiz-1",
            "questions": [
                {
                    "id": "question-1",
                    "type": "mcq",
                    "correct_option_id": "A",
                    "answer_text_en": "Photosynthesis",
                    "topic": "photosynthesis",
                    "evidence": {},
                }
            ],
        },
        status="approved",
    )
    service = EducationService(test_settings, temp_storage, translator=object())

    service.submit_answer(session_id, student["id"], "question-1", "A")
    service.submit_answer(session_id, student["id"], "question-1", "A")

    assert temp_storage.topic_stats(session_id) == [
        {"topic": "photosynthesis", "attempts": 1, "correct": 1}
    ]


@pytest.mark.parametrize("content_length", [b"not-a-number", b"-1"])
def test_upload_rejects_invalid_content_length(
    hardened_app: Any,
    content_length: bytes,
) -> None:
    ctx = hardened_app.state.ctx
    session_id = ctx.storage.create_session("Test", "teacher-token", "HARD01")
    status, payload = _request(
        hardened_app,
        "POST",
        f"/api/teacher/session/{session_id}/documents",
        query_string="name=test.txt",
        headers=[
            (b"content-type", b"application/octet-stream"),
            (b"content-length", content_length),
            (b"x-teacher-token", b"teacher-token"),
        ],
        body_chunks=[b"hello"],
    )

    assert status == 400
    assert "Content-Length" in payload["detail"]


def test_upload_rejects_oversize_declared_length(hardened_app: Any) -> None:
    ctx = hardened_app.state.ctx
    session_id = ctx.storage.create_session("Test", "teacher-token", "HARD02")
    status, _payload = _request(
        hardened_app,
        "POST",
        f"/api/teacher/session/{session_id}/documents",
        query_string="name=test.txt",
        headers=[
            (b"content-type", b"application/octet-stream"),
            (b"content-length", str(server_app.MAX_BYTES + 1).encode("ascii")),
            (b"x-teacher-token", b"teacher-token"),
        ],
        body_chunks=[b"small"],
    )

    assert status == 413


def test_upload_rejects_oversize_streamed_body(
    hardened_app: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_app, "MAX_BYTES", 8)
    ctx = hardened_app.state.ctx
    session_id = ctx.storage.create_session("Test", "teacher-token", "HARD03")
    status, _payload = _request(
        hardened_app,
        "POST",
        f"/api/teacher/session/{session_id}/documents",
        query_string="name=test.txt",
        headers=[
            (b"content-type", b"application/octet-stream"),
            (b"x-teacher-token", b"teacher-token"),
        ],
        body_chunks=[b"1234", b"56789"],
    )

    assert status == 413


def test_valid_upload_still_succeeds(hardened_app: Any) -> None:
    ctx = hardened_app.state.ctx
    session_id = ctx.storage.create_session("Test", "teacher-token", "HARD04")
    body = b"Photosynthesis converts light into chemical energy."
    status, payload = _request(
        hardened_app,
        "POST",
        f"/api/teacher/session/{session_id}/documents",
        query_string="name=lesson.txt",
        headers=[
            (b"content-type", b"text/plain"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"x-teacher-token", b"teacher-token"),
        ],
        body_chunks=[body],
    )

    assert status == 200
    assert payload["document"]["name"] == "lesson.txt"
    assert payload["chunks"] == 1


def test_teacher_session_includes_health_warnings(hardened_app: Any) -> None:
    ctx = hardened_app.state.ctx
    session_id = ctx.storage.create_session("Test", "teacher-token", "HARD05")
    status, payload = _request(
        hardened_app,
        "GET",
        f"/api/teacher/session/{session_id}",
        headers=[(b"x-teacher-token", b"teacher-token")],
    )

    assert status == 200
    assert "warnings" in payload
    assert payload["warnings"] == server_app._health_warnings(ctx)


def test_disabled_tts_uses_null_bidirectional_tts(hardened_app: Any) -> None:
    assert isinstance(hardened_app.state.ctx.tts, NullBidirectionalTts)
