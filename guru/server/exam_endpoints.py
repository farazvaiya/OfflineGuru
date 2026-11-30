"""Exam Mode API endpoints.

This module contains all exam-related REST and WebSocket endpoints.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import Any

from fastapi import Header, HTTPException, Query, Request, WebSocket
from pydantic import BaseModel, Field

from ..config import Settings
from ..education.exam import (
    ExamError,
    ExamService,
    extract_exam_pages,
    get_exam_paper_for_student,
)
from ..storage import Storage

log = logging.getLogger(__name__)


class SubmitExamAnswerBody(BaseModel):
    """Body of ``POST /api/student/exam/answer``."""

    exam_id: str = Field(min_length=1, max_length=40)
    question_id: str = Field(min_length=1, max_length=80)
    answer: str = Field(min_length=1, max_length=4000)


class CreateExamBody(BaseModel):
    """Body of ``POST /api/teacher/session/{session_id}/exam``.

    Declared here (and not as ``Any``) so FastAPI parses the JSON body
    instead of treating it as a query parameter.
    """

    title: str = Field(min_length=1, max_length=120)
    duration_min: int = Field(ge=1, le=480)
    paper_id: str = Field(min_length=1, max_length=40)


def register_exam_endpoints(
    app: Any,
    settings: Settings,
    storage: Storage,
    ctx: Any,
    current_network: Any,
    teacher_session: Any,
    student_ctx: Any,
) -> None:
    """Register all exam-related endpoints on the FastAPI app."""

    # ------------------------------------------------------------------
    # Teacher Exam Endpoints
    # ------------------------------------------------------------------

    @app.post("/api/teacher/session/{session_id}/exam/paper")
    async def upload_exam_paper(
        session_id: str,
        request: Request,
        x_teacher_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Upload exam paper as raw request body.

        Supports PDF, PNG, JPG, JPEG, WebP, TXT, MD, DOCX.
        Magic-byte detection, 25MB limit, zip-bomb protection.
        No python-multipart dependency.
        """
        teacher_session(session_id, x_teacher_token)

        # Get filename from query param or header
        filename = request.query_params.get("filename") or request.headers.get("x-filename")
        if not filename:
            raise HTTPException(400, "Filename required (query param 'filename' or header 'x-filename')")

        declared = int(request.headers.get("content-length") or 0)
        if declared > 25 * 1024 * 1024:
            raise HTTPException(413, "File is larger than 25 MB")

        data = await request.body()
        if not data:
            raise HTTPException(400, "Empty file")
        if len(data) > 25 * 1024 * 1024:
            raise HTTPException(413, "File is larger than 25 MB")

        try:
            paper = await asyncio.to_thread(extract_exam_pages, data, filename)
        except ExamError as exc:
            raise HTTPException(400, str(exc)) from exc

        # Store paper in materials
        paper_id = hashlib.sha256(data).hexdigest()[:12]
        paper_content = {
            "paper_id": paper_id,
            "original_filename": filename,
            "format": paper.format,
            "pages": paper.pages,
            "total_chars": paper.total_chars,
            "sha256": hashlib.sha256(data).hexdigest(),
        }

        storage.upsert_material(session_id, "exam_paper", paper_content, status="ready")

        ctx.bus.publish(
            {"type": "materials.updated", "session_id": session_id, "kind": "exam_paper", "status": "ready"},
            roles=("teacher",),
            session_id=session_id,
        )

        return {"paper": paper_content, "pages": len(paper.pages), "chars": paper.total_chars}

    @app.get("/api/teacher/session/{session_id}/exam/paper")
    async def get_exam_paper(
        session_id: str, x_teacher_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        """Get exam paper for a session."""
        teacher_session(session_id, x_teacher_token)
        material = storage.get_material(session_id, "exam_paper")
        if not material:
            # No paper uploaded yet is a normal state (the teacher console
            # polls this), so answer 200 instead of 404 to keep the browser
            # console clean.
            return {"id": None, "kind": "exam_paper", "status": "none", "content": {}}
        return material

    @app.post("/api/teacher/session/{session_id}/exam")
    async def create_exam(
        session_id: str,
        body: CreateExamBody,
        x_teacher_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Create an exam session (lobby state)."""
        teacher_session(session_id, x_teacher_token)

        # Verify paper exists
        paper = storage.get_material(session_id, "exam_paper")
        if not paper or paper.get("content", {}).get("paper_id") != body.paper_id:
            raise HTTPException(400, "Exam paper not found or paper_id mismatch")

        exam_service = ExamService(settings, storage)
        exam = exam_service.create_exam_session(session_id, body.title, body.duration_min, body.paper_id)

        return {
            "exam": {
                "id": exam.id,
                "session_id": exam.session_id,
                "title": exam.title,
                "paper_id": exam.paper_id,
                "duration_min": exam.duration_min,
                "status": exam.status,
                "created_at": exam.created_at,
            }
        }

    @app.get("/api/teacher/session/{session_id}/exam")
    async def list_exams(
        session_id: str, x_teacher_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        """List all exam sessions for a class session."""
        teacher_session(session_id, x_teacher_token)
        exam_service = ExamService(settings, storage)
        exams = exam_service.list_exam_sessions(session_id)
        return {
            "exams": [
                {
                    "id": e.id,
                    "title": e.title,
                    "duration_min": e.duration_min,
                    "status": e.status,
                    "created_at": e.created_at,
                    "started_at": e.started_at,
                    "ended_at": e.ended_at,
                    "host_internet_detected": e.host_internet_detected,
                }
                for e in exams
            ]
        }

    @app.post("/api/teacher/session/{session_id}/exam/{exam_id}/start")
    async def start_exam(
        session_id: str,
        exam_id: str,
        x_teacher_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Start an exam session.

        Blocks with 409 Conflict if host has internet (unless in test mode).
        """
        teacher_session(session_id, x_teacher_token)

        exam_service = ExamService(settings, storage)

        # Check host network status
        netstat = await current_network()
        host_online = netstat.online

        try:
            exam = exam_service.start_exam(session_id, exam_id, host_online)
        except ExamError as exc:
            raise HTTPException(409, str(exc)) from exc

        # Notify students via WebSocket
        ctx.bus.publish(
            {
                "type": "exam.started",
                "session_id": session_id,
                "exam_id": exam.id,
                "duration_min": exam.duration_min,
                "started_at": exam.started_at,
                "ended_at": exam.ended_at,
            },
            session_id=session_id,
        )

        return {
            "exam": {
                "id": exam.id,
                "status": exam.status,
                "started_at": exam.started_at,
                "ended_at": exam.ended_at,
                "duration_min": exam.duration_min,
            }
        }

    @app.post("/api/teacher/session/{session_id}/exam/{exam_id}/end")
    async def end_exam(
        session_id: str,
        exam_id: str,
        x_teacher_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """End an exam session."""
        teacher_session(session_id, x_teacher_token)

        exam_service = ExamService(settings, storage)
        exam = exam_service.end_exam(session_id, exam_id)

        ctx.bus.publish(
            {"type": "exam.ended", "session_id": session_id, "exam_id": exam.id},
            session_id=session_id,
        )

        return {"exam": {"id": exam.id, "status": exam.status, "ended_at": exam.ended_at}}

    @app.get("/api/teacher/session/{session_id}/exam/{exam_id}/answers")
    async def get_exam_answers(
        session_id: str,
        exam_id: str,
        x_teacher_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Get all submitted answers for an exam (teacher view)."""
        teacher_session(session_id, x_teacher_token)

        exam_service = ExamService(settings, storage)
        answers = exam_service.get_all_exam_answers(session_id, exam_id)

        # Enrich with student names
        students = {s["id"]: s["name"] for s in storage.list_students(session_id)}
        for ans in answers:
            ans["student_name"] = students.get(ans["student_id"], "unknown")

        return {"answers": answers}

    @app.get("/api/teacher/session/{session_id}/exam/audit")
    async def get_exam_audit_log(
        session_id: str,
        event_type: str | None = None,
        x_teacher_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Get exam audit log for a session."""
        teacher_session(session_id, x_teacher_token)

        exam_service = ExamService(settings, storage)
        audit = exam_service.get_audit_log(session_id, event_type)
        return {"audit": audit}

    # ------------------------------------------------------------------
    # Student Exam Endpoints
    # ------------------------------------------------------------------

    @app.get("/api/student/exam/{exam_id}/paper")
    async def student_exam_paper(
        exam_id: str,
        token: str = Query(...),
        student_online: bool = Query(default=False),
    ) -> dict[str, Any]:
        """Get exam paper for student with internet leak probe.

        Returns 403 Forbidden if student detects internet during restricted periods.
        Restricted: before start (lobby), during exam, after exam ends.
        """
        student, session = student_ctx(token)
        exam_service = ExamService(settings, storage)

        try:
            result = get_exam_paper_for_student(
                exam_service, session["id"], exam_id, student["id"], student_online
            )
        except ExamError as exc:
            # Check if it's an internet violation
            if "Internet access detected" in str(exc):
                # Push violation to teacher
                ctx.bus.publish(
                    {
                        "type": "exam.violation",
                        "session_id": session["id"],
                        "exam_id": exam_id,
                        "student_id": student["id"],
                        "student_name": student["name"],
                        "timestamp": time.time(),
                        "reason": "internet_detected",
                    },
                    roles=("teacher",),
                    session_id=session["id"],
                )
                raise HTTPException(403, "Internet access detected. Exam paper access denied.")
            raise HTTPException(404, str(exc))

        return result

    @app.post("/api/student/exam/answer")
    async def submit_exam_answer(
        body: SubmitExamAnswerBody,
        token: str = Query(...),
    ) -> dict[str, Any]:
        """Submit a free-text answer for an exam.

        Auto-locked server-side when timer expires.
        """
        student, session = student_ctx(token)
        exam_service = ExamService(settings, storage)

        # Get exam to check end time
        exam = exam_service.get_exam_session(session["id"], body.exam_id)
        if not exam:
            raise HTTPException(404, "Exam not found")

        exam_end_time = exam.ended_at or (exam.started_at + exam.duration_min * 60) if exam.started_at else 0

        try:
            result = exam_service.submit_answer(
                session["id"],
                body.exam_id,
                student["id"],
                body.question_id,
                body.answer.strip(),
                exam_end_time,
            )
        except ExamError as exc:
            if "Exam time has expired" in str(exc) or "not running" in str(exc).lower():
                raise HTTPException(409, str(exc)) from exc
            raise HTTPException(400, str(exc)) from exc

        # Notify teacher
        ctx.bus.publish(
            {
                "type": "exam.answer.submitted",
                "session_id": session["id"],
                "exam_id": body.exam_id,
                "student_id": student["id"],
                "question_id": body.question_id,
            },
            roles=("teacher",),
            session_id=session["id"],
        )

        return result

    @app.get("/api/student/exam/{exam_id}/answers")
    async def get_student_exam_answers(
        exam_id: str, token: str = Query(...)
    ) -> dict[str, Any]:
        """Get student's own answers for an exam."""
        student, session = student_ctx(token)

        exam_service = ExamService(settings, storage)
        answers = exam_service.get_student_answers(session["id"], exam_id, student["id"])
        return {"answers": answers}

    # ------------------------------------------------------------------
    # Exam Lobby WebSocket
    # ------------------------------------------------------------------

    @app.websocket("/ws/exam/lobby")
    async def ws_exam_lobby(ws: WebSocket, token: str) -> None:
        """Exam Lobby WebSocket for real-time exam events.

        Students connect with their token to receive:
        - exam.started: exam begins, includes duration and end time
        - exam.ended: exam ends
        - exam.locked: exam auto-locked due to timer expiry
        - exam.violation: another student's internet violation (teacher only)
        - exam.host_internet_detected: host gained internet mid-exam (teacher only)
        """
        student = storage.student_by_token(token)
        if not student:
            await ws.close(code=4401)
            return

        await ws.accept()
        sub = ctx.bus.subscribe("student", student["session_id"])

        # Also subscribe to teacher channel if student is teacher (for audit events)
        teacher_sub = None
        session_obj = storage.get_session(student["session_id"])
        if session_obj and storage.teacher_token_matches(student["session_id"], token):
            teacher_sub = ctx.bus.subscribe("teacher", student["session_id"])

        await ws.send_json(
            {"type": "hello", "role": "student", "student": {"id": student["id"], "name": student["name"]}}
        )

        try:
            # Pump from both subscriptions
            async def pump_sub(subscription: Any) -> None:
                while True:
                    try:
                        event = await asyncio.wait_for(
                            subscription.queue.get(), timeout=settings.server.heartbeat_s
                        )
                        await ws.send_json(event)
                        subscription.queue.task_done()
                    except TimeoutError:
                        await ws.send_json({"type": "ping", "t": time.time()})

            tasks = [asyncio.create_task(pump_sub(sub))]
            if teacher_sub:
                tasks.append(asyncio.create_task(pump_sub(teacher_sub)))

            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, (asyncio.CancelledError,)):
                    log.debug("ws closed: %s", exc)
        finally:
            ctx.bus.unsubscribe(sub)
            if teacher_sub:
                ctx.bus.unsubscribe(teacher_sub)