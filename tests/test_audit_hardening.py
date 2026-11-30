"""Audit-hardening regression suite (Phase C QA).

Independent re-verification of every Phase B fix plus the Exam Mode UI wiring:

* backend: bounded non-blocking TTS queue, idempotent ``topic_stats``, safe
  upload size handling, teacher-session ``warnings``, ``NullBidirectionalTts``
  when TTS is disabled;
* frontend: teacher transcript/reconnect/metrics behaviour, student audio
  mute toggle and connection status;
* exam UI: every exam endpoint used by the browser code must exist in the
  backend, and the UI must stay fully offline (no CDN, no ``innerHTML``).

These checks are deliberately written against the public surface (HTTP
responses, DOM ids, route table) rather than against internal helpers, so
they keep working if the implementation is refactored.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import guru.server.app as server_app
from guru.bilingual import NullBidirectionalTts
from guru.bus import EventBus
from guru.config import load_settings
from guru.net import NetworkStatus
from guru.pipeline import ClassroomPipeline
from guru.storage import Storage

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "guru" / "server" / "static"

TEACHER_JS = (STATIC / "teacher.js").read_text(encoding="utf-8")
STUDENT_JS = (STATIC / "student.js").read_text(encoding="utf-8")
TEACHER_HTML = (STATIC / "teacher.html").read_text(encoding="utf-8")
STUDENT_HTML = (STATIC / "student.html").read_text(encoding="utf-8")
EXAM_ENDPOINTS = (ROOT / "guru" / "server" / "exam_endpoints.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# ASGI helpers (no TestClient dependency, no extra packages)
# ---------------------------------------------------------------------------
async def _asgi_request(
    app: Any,
    method: str,
    path: str,
    *,
    query_string: str = "",
    headers: list[tuple[bytes, bytes]] | None = None,
    body_chunks: list[bytes] | None = None,
) -> tuple[int, dict[str, Any]]:
    chunks = body_chunks or []
    index = 0
    status = 500
    body = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal index
        if index >= len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[index]
        index += 1
        return {"type": "http.request", "body": chunk, "more_body": index < len(chunks)}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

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
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {"raw": body.decode("utf-8", errors="replace")}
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
def audit_app(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    settings = load_settings()
    settings.storage.db_path = str(tmp_path / "audit.db")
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


@pytest.fixture
def audit_session(audit_app: Any) -> dict[str, str]:
    """A real teacher session so upload endpoints get past authentication."""
    ctx = audit_app.state.ctx
    token = "audit-teacher-token"
    session_id = ctx.storage.create_session("Audit", token, "AUDIT1", "en", "bn")
    return {"session_id": session_id, "token": token}


def _upload(
    app: Any,
    session: dict[str, str],
    *,
    name: str = "notes.txt",
    content_length: bytes | None = None,
    chunks: list[bytes] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = [(b"content-type", b"text/plain"), (b"x-teacher-token", session["token"].encode())]
    if content_length is not None:
        headers.append((b"content-length", content_length))
    return _request(
        app,
        "POST",
        f"/api/teacher/session/{session['session_id']}/documents",
        query_string=f"name={name}",
        headers=headers,
        body_chunks=chunks if chunks is not None else [b"hello"],
    )


# ---------------------------------------------------------------------------
# Phase B 1: bounded, non-blocking TTS queue with a drop counter
# ---------------------------------------------------------------------------
def test_tts_queue_is_bounded_and_never_blocks(test_settings: Any, temp_storage: Storage) -> None:
    pipeline = ClassroomPipeline(
        test_settings, EventBus(), temp_storage, object(), object(), object()
    )
    for index in range(pipeline._tts_q.maxsize):
        pipeline._tts_q.put_nowait({"text": f"old-{index}"})

    started = time.monotonic()
    pipeline._enqueue_tts({"text": "newest"})
    elapsed = time.monotonic() - started

    assert elapsed < 0.5, "TTS enqueue must not block the caption path"
    assert pipeline._tts_q.qsize() <= pipeline._tts_q.maxsize
    assert pipeline.stats.tts_queue_drops >= 1
    assert pipeline.tts_queue_drops == pipeline.stats.tts_queue_drops
    assert pipeline.health()["stats"]["tts_queue_drops"] == pipeline.stats.tts_queue_drops


# ---------------------------------------------------------------------------
# Phase B 2: topic_stats must not double-count resubmitted answers
# ---------------------------------------------------------------------------
def test_topic_stats_not_inflated_by_resubmission(temp_storage: Storage, temp_session: dict[str, Any]) -> None:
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

    first = temp_storage.save_answer(**fields)
    second = temp_storage.save_answer(**{**fields, "answer": "A (revised)"})

    assert first == second, "resubmission must update the same answer row"
    stats = temp_storage.topic_stats(session_id)
    assert stats == [{"topic": "photosynthesis", "attempts": 1, "correct": 1}]


# ---------------------------------------------------------------------------
# Phase B 3: upload limits are enforced without a 500
# ---------------------------------------------------------------------------
def test_invalid_content_length_returns_400(audit_app: Any, audit_session: dict[str, str]) -> None:
    status, _payload = _upload(audit_app, audit_session, content_length=b"not-a-number")
    assert status == 400


def test_negative_content_length_returns_400(audit_app: Any, audit_session: dict[str, str]) -> None:
    status, _payload = _upload(audit_app, audit_session, content_length=b"-17")
    assert status == 400


def test_oversized_declared_upload_returns_413(audit_app: Any, audit_session: dict[str, str]) -> None:
    from guru.education.documents import MAX_BYTES

    status, _payload = _upload(
        audit_app,
        audit_session,
        name="huge.txt",
        content_length=str(MAX_BYTES + 1).encode(),
        chunks=[b"x" * 16],
    )
    assert status == 413


def test_oversized_streamed_upload_returns_413(audit_app: Any, audit_session: dict[str, str]) -> None:
    from guru.education.documents import MAX_BYTES

    chunk = b"x" * (1024 * 1024)
    chunks = [chunk] * (MAX_BYTES // len(chunk) + 2)
    status, _payload = _upload(audit_app, audit_session, name="huge.txt", chunks=chunks)
    assert status == 413


# ---------------------------------------------------------------------------
# Phase B 4 + 5: teacher session warnings and the disabled-TTS implementation
# ---------------------------------------------------------------------------
def test_teacher_session_response_includes_warnings(audit_app: Any) -> None:
    ctx = audit_app.state.ctx
    session_id = ctx.storage.create_session("Audit", "teacher-token", "AUDIT1", "en", "bn")

    status, payload = _request(
        audit_app,
        "GET",
        f"/api/teacher/session/{session_id}",
        headers=[(b"x-teacher-token", b"teacher-token")],
    )

    assert status == 200
    assert "warnings" in payload, "teacher session payload must expose health warnings"
    assert isinstance(payload["warnings"], list)


def test_disabled_tts_uses_null_bidirectional_tts(audit_app: Any) -> None:
    assert isinstance(audit_app.state.ctx.tts, NullBidirectionalTts)


# ---------------------------------------------------------------------------
# Exam API bodies must be parsed from the JSON body, not from query params
# ---------------------------------------------------------------------------
def test_create_exam_accepts_a_json_body(audit_app: Any, audit_session: dict[str, str]) -> None:
    paper = b"1. What is photosynthesis?\n2. Where is chlorophyll?\n"
    status, payload = _request(
        audit_app,
        "POST",
        f"/api/teacher/session/{audit_session['session_id']}/exam/paper",
        query_string="filename=paper.txt",
        headers=[
            (b"content-type", b"text/plain"),
            (b"x-teacher-token", audit_session["token"].encode()),
        ],
        body_chunks=[paper],
    )
    assert status == 200, payload
    paper_id = payload["paper"]["paper_id"]

    status, payload = _request(
        audit_app,
        "POST",
        f"/api/teacher/session/{audit_session['session_id']}/exam",
        headers=[
            (b"content-type", b"application/json"),
            (b"x-teacher-token", audit_session["token"].encode()),
        ],
        body_chunks=[
            json.dumps(
                {"title": "Audit exam", "duration_min": 5, "paper_id": paper_id}
            ).encode()
        ],
    )
    assert status == 200, payload
    assert payload["exam"]["title"] == "Audit exam"
    assert payload["exam"]["duration_min"] == 5


def test_create_exam_rejects_invalid_body(audit_app: Any, audit_session: dict[str, str]) -> None:
    status, _payload = _request(
        audit_app,
        "POST",
        f"/api/teacher/session/{audit_session['session_id']}/exam",
        headers=[
            (b"content-type", b"application/json"),
            (b"x-teacher-token", audit_session["token"].encode()),
        ],
        body_chunks=[json.dumps({"title": "", "duration_min": 0}).encode()],
    )
    assert status == 422


def test_listing_exams_survives_stored_answers(audit_app: Any, audit_session: dict[str, str]) -> None:
    """Answer rows share the "exam_" material prefix and must not be parsed
    as exam sessions (that used to crash the endpoint with a 500)."""
    ctx = audit_app.state.ctx
    session_id = audit_session["session_id"]
    exam_id = "exam123"
    ctx.storage.upsert_material(
        session_id,
        f"exam_{exam_id}",
        {
            "id": exam_id,
            "session_id": session_id,
            "title": "Audit exam",
            "paper_id": "paper-1",
            "duration_min": 5,
            "status": "lobby",
            "created_at": 1.0,
            "started_at": None,
            "ended_at": None,
            "host_internet_detected": False,
        },
        status="lobby",
    )
    # A stored answer row: same prefix, different shape.
    ctx.storage.upsert_material(
        session_id,
        f"exam_answer_{exam_id}_student1_q1",
        {"exam_id": exam_id, "question_id": "q1", "answer": "Sunlight"},
        status="submitted",
    )

    status, payload = _request(
        audit_app,
        "GET",
        f"/api/teacher/session/{session_id}/exam",
        headers=[(b"x-teacher-token", audit_session["token"].encode())],
    )
    assert status == 200, payload
    assert [exam["id"] for exam in payload["exams"]] == [exam_id]


def test_missing_materials_answer_without_404(audit_app: Any, audit_session: dict[str, str]) -> None:
    """The teacher console polls these endpoints; a 404 would show up as a
    browser console error on every poll."""
    session_id = audit_session["session_id"]
    for kind in ("summary", "quiz"):
        status, payload = _request(
            audit_app,
            "GET",
            f"/api/teacher/session/{session_id}/materials/{kind}",
            headers=[(b"x-teacher-token", audit_session["token"].encode())],
        )
        assert status == 200, payload
        assert payload["status"] == "none"

    status, payload = _request(
        audit_app,
        "GET",
        f"/api/teacher/session/{session_id}/exam/paper",
        headers=[(b"x-teacher-token", audit_session["token"].encode())],
    )
    assert status == 200, payload
    assert payload["status"] == "none"


# ---------------------------------------------------------------------------
# Phase B frontend: teacher console
# ---------------------------------------------------------------------------
def test_teacher_does_not_overwrite_translation_with_empty_string() -> None:
    assert 'bn: ""' not in TEACHER_JS, "teacher.js must not inject an empty translation"
    assert "mergeSegment(msg.segment || {})" in TEACHER_JS


def test_teacher_preserves_previous_translation_on_empty_update() -> None:
    merge_body = re.search(
        r"function mergeSegment\(seg\)\s*\{(?P<body>.*?)\n\}", TEACHER_JS, re.DOTALL
    )
    assert merge_body is not None, "mergeSegment() must exist in teacher.js"
    body = merge_body.group("body")
    assert "prev" in body and "bn" in body, "mergeSegment() must reconcile with the previous segment"


def test_teacher_reloads_segments_on_websocket_open() -> None:
    open_block = re.search(r"ws\.onopen\s*=\s*\(\)\s*=>\s*\{(?P<body>.*?)\n\s*\};", TEACHER_JS, re.DOTALL)
    assert open_block is not None, "teacher.js must define ws.onopen"
    assert "loadSegments(" in open_block.group("body"), "ws.onopen must call loadSegments()"


def test_teacher_live_metrics_are_populated() -> None:
    assert 'id="liveMetrics"' in TEACHER_HTML
    assert "function renderLiveMetrics(" in TEACHER_JS
    assert "liveMetrics" in TEACHER_JS
    metrics_block = re.search(
        r"function renderLiveMetrics\([^)]*\)\s*\{(?P<body>.*?)\n\}", TEACHER_JS, re.DOTALL
    )
    assert metrics_block is not None
    assert "textContent" in metrics_block.group("body"), "metrics must be rendered with textContent"


# ---------------------------------------------------------------------------
# Phase B frontend: student client
# ---------------------------------------------------------------------------
def test_student_audio_button_is_a_toggle() -> None:
    assert 'id="audioBtn"' in STUDENT_HTML
    assert "$(\"audioBtn\").onclick = toggleAutomaticAudio;" in STUDENT_JS
    assert "function toggleAutomaticAudio(" in STUDENT_JS
    assert "function muteAutomaticAudio(" in STUDENT_JS


def test_student_mute_stops_playback_and_clears_queue() -> None:
    mute_body = re.search(
        r"function muteAutomaticAudio\(\)\s*\{(?P<body>.*?)\n\}", STUDENT_JS, re.DOTALL
    )
    assert mute_body is not None, "muteAutomaticAudio() must exist"
    body = mute_body.group("body")
    assert "activeSource" in body, "muting must stop the active audio source"
    assert "audioQueue" in body or "queued" in body, "muting must clear the auto-queue"


def test_student_connection_status_only_shows_live_after_open() -> None:
    close_block = re.search(r"ws\.onclose\s*=\s*\(\)\s*=>\s*\{(?P<body>.*?)\n\s*\};", STUDENT_JS, re.DOTALL)
    open_block = re.search(r"ws\.onopen\s*=\s*\(\)\s*=>\s*\{(?P<body>.*?)\n\s*\};", STUDENT_JS, re.DOTALL)
    assert close_block is not None and open_block is not None
    assert "লাইভ" not in close_block.group("body"), "ws.onclose must not claim the session is live"
    assert "লাইভ" in open_block.group("body"), "only ws.onopen may mark the session live"


# ---------------------------------------------------------------------------
# Offline guarantees for the shipped frontend
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name",
    ["teacher.html", "student.html", "teacher.js", "student.js"],
)
def test_static_assets_have_no_external_urls(name: str) -> None:
    text = (STATIC / name).read_text(encoding="utf-8")
    offenders = re.findall(r"https?://[^\s\"'<>)]+", text)
    assert offenders == [], f"{name} must not reference remote resources: {offenders}"


@pytest.mark.parametrize(
    "name",
    ["teacher.html", "student.html", "teacher.js", "student.js"],
)
def test_static_assets_do_not_use_inner_html(name: str) -> None:
    text = (STATIC / name).read_text(encoding="utf-8")
    code = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith(("*", "//"))
    )
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML|document\.write", code), (
        f"{name} must render untrusted content with textContent only"
    )


# ---------------------------------------------------------------------------
# Exam Mode UI wiring
# ---------------------------------------------------------------------------
def _registered_routes() -> set[str]:
    return set(re.findall(r'@app\.(?:get|post|put|delete|websocket)\("([^"]+)"', EXAM_ENDPOINTS))


def _js_exam_paths() -> list[str]:
    pattern = re.compile(r"[\"'`](/api/[^\"'`]*?/exam[^\"'`]*)[\"'`]")
    return [match for source in (TEACHER_JS, STUDENT_JS) for match in pattern.findall(source)]


def _expand_js_path(path: str) -> list[str]:
    """Turn a JS template path into concrete path candidates.

    ``${action}`` selects between the start/end exam routes, every other
    template expression stands for one path segment.
    """
    base = path.split("?", 1)[0]
    if "${action}" in base:
        return [base.replace("${action}", verb) for verb in ("start", "end")]
    return [re.sub(r"\$\{[^}]+\}", "X", base)]


def test_exam_ui_references_only_real_backend_routes() -> None:
    routes = _registered_routes()
    assert routes, "exam endpoints must be registered in exam_endpoints.py"

    patterns = []
    for route in routes:
        pattern = re.escape(route)
        pattern = re.sub(r"\\\{[^}]+\\\}", r"[^/]+", pattern)
        patterns.append(re.compile("^" + pattern + "$"))

    used = _js_exam_paths()
    assert used, "the browser code must call the exam API"

    for path in used:
        for candidate in _expand_js_path(path):
            assert any(pattern.match(candidate) for pattern in patterns), (
                f"frontend calls {candidate!r} which is not a registered exam route"
            )


def test_teacher_exam_panel_elements_exist() -> None:
    for element_id in (
        "examPanel",
        "examPaperFile",
        "examPaperUploadBtn",
        "examTitle",
        "examDuration",
        "examCreateBtn",
        "examError",
        "examList",
        "examPaperStatus",
    ):
        assert f'id="{element_id}"' in TEACHER_HTML, f"teacher.html must define #{element_id}"
    for element_id in (
        "examPaperFile",
        "examPaperUploadBtn",
        "examTitle",
        "examDuration",
        "examCreateBtn",
        "examError",
        "examList",
        "examPaperStatus",
    ):
        assert f'"{element_id}"' in TEACHER_JS, f"teacher.js must use #{element_id}"


def test_student_exam_panel_elements_exist() -> None:
    for element_id in (
        "examPanel",
        "examStatus",
        "examIdInput",
        "examJoinBtn",
        "examError",
        "examTimerBox",
        "examPaperBox",
        "examQuestions",
        "examSubmitBtn",
    ):
        assert f'id="{element_id}"' in STUDENT_HTML, f"student.html must define #{element_id}"
    for element_id in (
        "examStatus",
        "examIdInput",
        "examJoinBtn",
        "examError",
        "examTimerBox",
        "examPaperBox",
        "examQuestions",
        "examSubmitBtn",
    ):
        assert f'"{element_id}"' in STUDENT_JS, f"student.js must use #{element_id}"


def test_exam_errors_are_surfaced_to_the_user() -> None:
    assert "examError" in TEACHER_JS
    assert "examError" in STUDENT_JS
    assert "showExamError" in TEACHER_JS
    assert "showExamError" in STUDENT_JS
