"""Strictly Offline Timed Exam Mode.

This module implements the exam paper upload, exam lobby WebSocket, and
offline enforcement for the strictly offline timed exam feature.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Settings
from ..storage import Storage

log = logging.getLogger(__name__)

# Magic bytes for file type detection (no python-multipart dependency)
MAGIC_BYTES = {
    b"%PDF": ".pdf",
    b"\x89PNG\r\n\x1a\n": ".png",
    b"\xff\xd8\xff": ".jpg",
    b"\xff\xd8\xff\xe0\x00\x10JFIF": ".jpg",
    b"\xff\xd8\xff\xe1": ".jpg",
    b"RIFF": ".webp",  # WebP starts with RIFF....WEBP
    b"PK\x03\x04": ".docx",  # DOCX is a zip file
    b"PK\x05\x06": ".docx",
    b"PK\x07\x08": ".docx",
}

# Maximum file size (25 MB)
MAX_EXAM_BYTES = 25 * 1024 * 1024

# Maximum declared uncompressed size for zip-based formats (zip-bomb protection)
MAX_DECLARED_SIZE = MAX_EXAM_BYTES * 8

# Supported exam paper formats
EXAM_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt", ".md", ".docx"}

# Image suffixes that need OCR (not implemented in offline mode)
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class ExamError(ValueError):
    """Raised for any exam-related error."""


@dataclass(frozen=True)
class ExamPaper:
    """Parsed exam paper content."""
    pages: list[str]  # One entry per page/slide
    format: str
    total_chars: int


def detect_format(data: bytes, filename: str) -> str:
    """Detect file format from magic bytes and filename extension.

    Args:
        data: File content bytes
        filename: Original filename (fallback)

    Returns:
        File extension with leading dot (e.g., '.pdf')

    Raises:
        ExamError: If format cannot be determined or is unsupported
    """
    # Check magic bytes first
    for magic, ext in MAGIC_BYTES.items():
        if data.startswith(magic):
            if ext == ".webp":
                # Verify it's actually WebP (RIFF....WEBP)
                if len(data) >= 12 and data[8:12] == b"WEBP":
                    return ".webp"
            elif ext == ".docx":
                # Could be any zip-based format, verify by checking for DOCX structure
                # We'll do a more thorough check in extract_exam_pages
                return ".docx"
            return ext

    # Fallback to filename extension
    ext = Path(filename).suffix.lower()
    if ext in EXAM_SUFFIXES:
        return ext

    allowed = ", ".join(sorted(EXAM_SUFFIXES))
    raise ExamError(f"Unsupported file type; allowed: {allowed}")


def check_zip_bomb(data: bytes, max_declared: int = MAX_DECLARED_SIZE) -> None:
    """Check for zip bomb by examining declared uncompressed size.

    Args:
        data: File content (for zip-based formats)
        max_declared: Maximum allowed declared size

    Raises:
        ExamError: If declared size exceeds limit
    """
    try:
        import zipfile
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            declared = sum(info.file_size for info in zf.infolist())
            if declared > max_declared:
                raise ExamError(
                    f"File expands to {declared // (1024 * 1024)} MB (limit: "
                    f"{max_declared // (1024 * 1024)} MB)"
                )
    except zipfile.BadZipFile:
        raise ExamError("Invalid or corrupted zip-based file")
    except ExamError:
        raise
    except Exception as exc:
        raise ExamError(f"Zip bomb check failed: {exc}") from exc


def validate_exam_upload(data: bytes, filename: str) -> str:
    """Validate exam paper upload.

    Args:
        data: Raw file bytes
        filename: Original filename

    Returns:
        Detected file extension

    Raises:
        ExamError: If validation fails
    """
    if not data:
        raise ExamError("The uploaded file is empty")

    if len(data) > MAX_EXAM_BYTES:
        raise ExamError(f"File is larger than {MAX_EXAM_BYTES // (1024 * 1024)} MB")

    ext = detect_format(data, filename)

    if ext not in EXAM_SUFFIXES:
        allowed = ", ".join(sorted(EXAM_SUFFIXES))
        raise ExamError(f"Unsupported file type {ext}; allowed: {allowed}")

    # Zip-bomb check for zip-based formats
    if ext in {".docx", ".pptx"}:
        check_zip_bomb(data)

    return ext


def extract_exam_pages(data: bytes, filename: str) -> ExamPaper:
    """Extract text content from exam paper.

    Args:
        data: Raw file bytes
        filename: Original filename

    Returns:
        ExamPaper with extracted text per page

    Raises:
        ExamError: If extraction fails
    """
    ext = validate_exam_upload(data, filename)

    if ext == ".pdf":
        pages = _extract_pdf(data)
    elif ext == ".docx":
        pages = _extract_docx(data)
    elif ext in IMAGE_SUFFIXES:
        # Images cannot be OCR'd offline - store as single page with note
        pages = [f"[Image: {Path(filename).name} — OCR not available in offline mode]"]
    elif ext in {".txt", ".md"}:
        text = data.decode("utf-8", errors="replace")
        pages = [text]
    else:
        raise ExamError(f"Unsupported format: {ext}")

    total_chars = sum(len(p) for p in pages)
    if total_chars > 400_000:
        raise ExamError("Extracted text exceeds 400,000 characters")

    if not any(p.strip() for p in pages):
        raise ExamError(
            "No extractable text found. For images, OCR is not available in offline mode."
        )

    return ExamPaper(pages=pages, format=ext.lstrip("."), total_chars=total_chars)


def _extract_pdf(data: bytes) -> list[str]:
    """Extract text from PDF."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ExamError("Encrypted PDFs are not supported")
        if len(reader.pages) > 400:
            raise ExamError("PDF has more than 400 pages")
        return [page.extract_text() or "" for page in reader.pages]
    except ExamError:
        raise
    except Exception as exc:
        raise ExamError(f"Could not read PDF: {exc}") from exc


def _extract_docx(data: bytes) -> list[str]:
    """Extract text from DOCX."""
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ExamError("Invalid DOCX: missing word/document.xml")
            xml_content = zf.read("word/document.xml")
        return [_docx_text(xml_content)]
    except ExamError:
        raise
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ExamError(f"Could not read DOCX: {exc}") from exc


def _docx_text(xml: bytes) -> str:
    """Extract text from DOCX word/document.xml."""
    from xml.etree import ElementTree as ET

    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ""

    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: list[str] = []
    for paragraph in root.iter(f"{W}p"):
        text = "".join(node.text or "" for node in paragraph.iter(f"{W}t")).strip()
        if text:
            lines.append(text)
    for table in root.iter(f"{W}tbl"):
        for row in table.iter(f"{W}tr"):
            row_text = []
            for cell in row.iter(f"{W}tc"):
                cell_text = "".join(node.text or "" for node in cell.iter(f"{W}t")).strip()
                if cell_text:
                    row_text.append(cell_text)
            if row_text:
                lines.append(" | ".join(row_text))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Exam Session Management
# ---------------------------------------------------------------------------

@dataclass
class ExamSession:
    """Exam session state."""
    id: str
    session_id: str
    title: str
    paper_id: str | None
    duration_min: int
    status: str  # "lobby", "running", "ended", "locked"
    created_at: float
    started_at: float | None
    ended_at: float | None
    host_internet_detected: bool = False


_EXAM_SESSION_FIELDS = frozenset(
    {
        "id",
        "session_id",
        "title",
        "paper_id",
        "duration_min",
        "status",
        "created_at",
        "started_at",
        "ended_at",
        "host_internet_detected",
    }
)


def _exam_session_from_content(content: Any) -> ExamSession:
    """Build an ExamSession from stored material content.

    Unknown keys are ignored so a richer material (for example a stored
    answer row) can never crash the exam endpoints.
    """
    data = {key: value for key, value in dict(content or {}).items() if key in _EXAM_SESSION_FIELDS}
    data.setdefault("id", "")
    data.setdefault("session_id", "")
    data.setdefault("title", "")
    data.setdefault("duration_min", 0)
    data.setdefault("status", "lobby")
    data.setdefault("created_at", 0.0)
    return ExamSession(**data)


class ExamService:
    """Manages exam sessions and enforcement."""

    def __init__(self, settings: Settings, storage: Storage) -> None:
        self.settings = settings
        self.storage = storage

    # -- Exam Paper Upload --

    def upload_exam_paper(self, session_id: str, data: bytes, filename: str) -> dict[str, Any]:
        """Upload and parse exam paper for a session."""
        # Verify session exists
        session = self.storage.get_session(session_id)
        if not session:
            raise ExamError("Session not found")

        # Extract paper content
        paper = extract_exam_pages(data, filename)

        # Store paper in materials table with kind="exam_paper"
        paper_id = uuid.uuid4().hex[:12]
        paper_content = {
            "paper_id": paper_id,
            "original_filename": filename,
            "format": paper.format,
            "pages": paper.pages,
            "total_chars": paper.total_chars,
            "sha256": hashlib.sha256(data).hexdigest(),
        }

        self.storage.upsert_material(session_id, "exam_paper", paper_content, status="ready")
        return paper_content

    def get_exam_paper(self, session_id: str) -> dict[str, Any] | None:
        """Get exam paper for a session."""
        material = self.storage.get_material(session_id, "exam_paper")
        return material.get("content") if material else None

    # -- Exam Session Management --

    def create_exam_session(
        self,
        session_id: str,
        title: str,
        duration_min: int,
        paper_id: str,
    ) -> ExamSession:
        """Create a new exam session (lobby state)."""
        exam_id = uuid.uuid4().hex[:12]
        now = time.time()

        exam_data = {
            "id": exam_id,
            "session_id": session_id,
            "title": title,
            "paper_id": paper_id,
            "duration_min": duration_min,
            "status": "lobby",
            "created_at": now,
            "started_at": None,
            "ended_at": None,
            "host_internet_detected": False,
        }

        self.storage.upsert_material(session_id, f"exam_{exam_id}", exam_data, status="lobby")
        return ExamSession(**exam_data)

    def get_exam_session(self, session_id: str, exam_id: str) -> ExamSession | None:
        """Get exam session by ID."""
        material = self.storage.get_material(session_id, f"exam_{exam_id}")
        if not material:
            return None
        content = material.get("content", {})
        return _exam_session_from_content(content)

    def list_exam_sessions(self, session_id: str) -> list[ExamSession]:
        """List all exam sessions for a class session."""
        exams = []
        # Exam sessions live in materials named "exam_<id>". Other exam-related
        # materials (the paper, the per-answer records) share the prefix and
        # must not be parsed as exam sessions.
        with self.storage._lock:
            rows = self.storage._conn.execute(
                "SELECT content_json FROM materials WHERE session_id=? AND kind LIKE 'exam_%' "
                "AND kind != 'exam_paper' AND kind NOT LIKE 'exam_answer_%' ORDER BY created_at",
                (session_id,),
            ).fetchall()
        for row in rows:
            content = json.loads(row["content_json"])
            exams.append(_exam_session_from_content(content))
        return exams

    def start_exam(self, session_id: str, exam_id: str, host_online: bool) -> ExamSession:
        """Start an exam session.

        Args:
            session_id: Class session ID
            exam_id: Exam ID
            host_online: Whether host has internet (from network probe)

        Returns:
            Updated exam session

        Raises:
            ExamError: If exam cannot be started (e.g., host has internet)
        """
        exam = self.get_exam_session(session_id, exam_id)
        if not exam:
            raise ExamError("Exam not found")

        if exam.status != "lobby":
            raise ExamError(f"Exam is not in lobby state (current: {exam.status})")

        # Host offline gate: block if internet detected and not in test mode
        if host_online and not self._is_test_mode():
            raise ExamError("Host has internet access. Exam must be run in strictly offline mode.")

        now = time.time()
        exam.status = "running"
        exam.started_at = now
        exam.ended_at = now + exam.duration_min * 60
        exam.host_internet_detected = host_online

        self.storage.upsert_material(
            session_id, f"exam_{exam_id}",
            exam.__dict__, status="running"
        )
        return exam

    def _is_test_mode(self) -> bool:
        """Check if running in test mode (GURU_SERVER__ONLINE_PROBE=false)."""
        val = self.settings.server.online_probe
        if isinstance(val, str):
            return val.lower() in ("false", "0", "no", "off")
        return val is False

    def check_host_internet(self, session_id: str, exam_id: str, host_online: bool) -> bool:
        """Check host internet status during exam.

        If host gains internet mid-exam:
        - Keep exam running
        - Block new joins
        - Push teacher alert
        - Log audit event

        Returns:
            True if internet was detected (and wasn't before)
        """
        exam = self.get_exam_session(session_id, exam_id)
        if not exam or exam.status != "running":
            return False

        if host_online and not exam.host_internet_detected:
            # Host just gained internet
            exam.host_internet_detected = True
            self.storage.upsert_material(
                session_id, f"exam_{exam_id}",
                exam.__dict__, status="running"
            )
            # Log audit event
            self._log_audit(session_id, "exam.host_internet_detected", {
                "exam_id": exam_id,
                "timestamp": time.time(),
            })
            # TODO: Push teacher alert via WebSocket
            return True

        return False

    def end_exam(self, session_id: str, exam_id: str) -> ExamSession:
        """End an exam session."""
        exam = self.get_exam_session(session_id, exam_id)
        if not exam:
            raise ExamError("Exam not found")

        exam.status = "ended"
        exam.ended_at = time.time()

        self.storage.upsert_material(
            session_id, f"exam_{exam_id}",
            exam.__dict__, status="ended"
        )
        return exam

    def lock_exam(self, session_id: str, exam_id: str) -> ExamSession:
        """Auto-lock exam when timer expires."""
        exam = self.get_exam_session(session_id, exam_id)
        if not exam:
            raise ExamError("Exam not found")

        exam.status = "locked"

        self.storage.upsert_material(
            session_id, f"exam_{exam_id}",
            exam.__dict__, status="locked"
        )
        return exam

    # -- Student Answer Submission --

    def submit_answer(
        self,
        session_id: str,
        exam_id: str,
        student_id: str,
        question_id: str,
        answer: str,
        exam_end_time: float | None = None,
    ) -> dict[str, Any]:
        """Submit a free-text answer for an exam.

        Args:
            session_id: Class session ID
            exam_id: Exam ID
            student_id: Student ID
            question_id: Question identifier
            answer: Free-text answer
            exam_end_time: Server-side exam end timestamp

        Returns:
            Submission result

        Raises:
            ExamError: If exam is locked or not running
        """
        exam = self.get_exam_session(session_id, exam_id)
        if not exam:
            raise ExamError("Exam not found")

        if exam.status != "running":
            raise ExamError(f"Exam is not running (status: {exam.status})")

        now = time.time()
        # Compute exam end time if not provided
        if exam_end_time is None:
            if exam.ended_at is not None:
                exam_end_time = exam.ended_at
            elif exam.started_at is not None:
                exam_end_time = exam.started_at + exam.duration_min * 60
            else:
                exam_end_time = float('inf')
        
        if now >= exam_end_time:
            # Auto-lock
            self.lock_exam(session_id, exam_id)
            raise ExamError("Exam time has expired")

        # Store answer
        answer_id = uuid.uuid4().hex[:12]
        answer_data = {
            "id": answer_id,
            "exam_id": exam_id,
            "session_id": session_id,
            "student_id": student_id,
            "question_id": question_id,
            "answer": answer[:2000],
            "submitted_at": now,
            "auto_locked": False,
        }

        # Use materials table for exam answers (kind="exam_answer_{exam_id}")
        self.storage.upsert_material(
            session_id,
            f"exam_answer_{exam_id}_{student_id}_{question_id}",
            answer_data,
            status="submitted",
        )

        return {"answer_id": answer_id, "submitted_at": now, "status": "submitted"}

    def get_student_answers(self, session_id: str, exam_id: str, student_id: str) -> list[dict]:
        """Get all answers submitted by a student for an exam."""
        with self.storage._lock:
            rows = self.storage._conn.execute(
                """SELECT content_json FROM materials
                   WHERE session_id=? AND kind LIKE ? AND status='submitted'""",
                (session_id, f"exam_answer_{exam_id}_{student_id}_%"),
            ).fetchall()
        return [json.loads(row["content_json"]) for row in rows]

    def get_all_exam_answers(self, session_id: str, exam_id: str) -> list[dict]:
        """Get all answers for an exam (teacher view)."""
        with self.storage._lock:
            rows = self.storage._conn.execute(
                """SELECT content_json FROM materials
                   WHERE session_id=? AND kind LIKE ? AND status='submitted'""",
                (session_id, f"exam_answer_{exam_id}_%"),
            ).fetchall()
        return [json.loads(row["content_json"]) for row in rows]

    # -- Client Internet Leak Probe --

    def check_student_internet(
        self,
        session_id: str,
        exam_id: str,
        student_id: str,
        student_reports_online: bool,
        exam_started: bool,
        exam_ended: bool,
    ) -> dict[str, Any]:
        """Check if student is violating offline requirement.

        Students must be offline:
        - Before exam starts (when fetching paper)
        - During exam
        - After exam ends (until they leave)

        Args:
            session_id: Class session ID
            exam_id: Exam ID
            student_id: Student ID
            student_reports_online: Whether student's browser reports navigator.onLine=true
            exam_started: Whether exam has started
            exam_ended: Whether exam has ended

        Returns:
            Dict with 'allowed' (bool) and 'violation' (dict or None)

        If violation: returns 403 Forbidden response data + pushes exam.violation to teacher
        """
        exam = self.get_exam_session(session_id, exam_id)
        if not exam:
            return {"allowed": False, "violation": {"reason": "exam_not_found"}}

        # Check if student reports online during restricted periods
        # Restricted: before start (lobby) AND after end
        # During exam: also restricted
        restricted = not exam_started or exam_ended or (exam.status == "running")

        if student_reports_online and restricted:
            violation = {
                "type": "exam.violation",
                "session_id": session_id,
                "exam_id": exam_id,
                "student_id": student_id,
                "timestamp": time.time(),
                "reason": "internet_detected",
                "context": "pre_start" if not exam_started else ("post_end" if exam_ended else "during_exam"),
            }
            self._log_audit(session_id, "exam.violation", violation)
            # TODO: Push to teacher via WebSocket
            return {"allowed": False, "violation": violation}

        return {"allowed": True, "violation": None}

    # -- Audit Logging --

    def _log_audit(self, session_id: str, event_type: str, data: dict) -> None:
        """Log audit event to storage."""
        audit_id = uuid.uuid4().hex[:12]
        audit_data = {
            "audit_id": audit_id,
            "session_id": session_id,
            "event_type": event_type,
            "data": data,
            "timestamp": time.time(),
        }
        self.storage.upsert_material(
            session_id,
            f"audit_{audit_id}",
            audit_data,
            status="logged",
        )

    def get_audit_log(self, session_id: str, event_type: str | None = None) -> list[dict]:
        """Get audit log for a session."""
        kind_pattern = f"audit_%{event_type}%" if event_type else "audit_%"
        with self.storage._lock:
            rows = self.storage._conn.execute(
                """SELECT content_json FROM materials
                   WHERE session_id=? AND kind LIKE ? ORDER BY created_at""",
                (session_id, kind_pattern),
            ).fetchall()
        return [json.loads(row["content_json"]) for row in rows]


# ---------------------------------------------------------------------------
# Utility Functions
# ---------------------------------------------------------------------------

def get_exam_paper_for_student(
    exam_service: ExamService,
    session_id: str,
    exam_id: str,
    student_id: str,
    student_reports_online: bool,
) -> dict[str, Any]:
    """Get exam paper for student with internet leak check.

    This is called before serving the exam paper to a student.
    """
    # Check if student is allowed to view paper
    exam = exam_service.get_exam_session(session_id, exam_id)
    if not exam:
        raise ExamError("Exam not found")

    exam_started = exam.status == "running"
    exam_ended = exam.status in ("ended", "locked")

    result = exam_service.check_student_internet(
        session_id, exam_id, student_id,
        student_reports_online, exam_started, exam_ended
    )

    if not result["allowed"]:
        raise ExamError("Internet access detected. Exam paper access denied.")

    paper = exam_service.get_exam_paper(session_id)
    if not paper:
        raise ExamError("Exam paper not found")

    return {
        "paper": paper,
        "exam": {
            "id": exam.id,
            "title": exam.title,
            "duration_min": exam.duration_min,
            "status": exam.status,
            "started_at": exam.started_at,
            "ended_at": exam.ended_at,
        },
    }