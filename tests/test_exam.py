"""Exam Mode tests: paper upload, lobby, offline enforcement, internet leak probe."""

from __future__ import annotations

import hashlib
import io
import time
import zipfile
from pathlib import Path

import pytest

from guru.education.exam import (
    get_exam_paper_for_student,
    ExamError,
    ExamService,
    detect_format,
    extract_exam_pages,
    validate_exam_upload,
    check_zip_bomb,
)
from guru.config import load_settings
from guru.storage import Storage

# Sample PDF content - create a valid PDF using pypdf
import io as _io
from pypdf import PdfWriter

def _make_sample_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = _io.BytesIO()
    writer.write(buf)
    return buf.getvalue()

SAMPLE_PDF = _make_sample_pdf()

# Sample PNG (1x1 pixel)
SAMPLE_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDAT\x08\xd7c\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x00\x00\x00\x00IEND\xaeB`\x82"

# Sample JPEG
SAMPLE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

# Sample WebP
SAMPLE_WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8 \x10\x00\x00\x00\x10\x00\x00\x00\x00\x00\x00\x00\x00"

# Sample DOCX (minimal valid DOCX zip)
def _make_sample_docx() -> bytes:
    buf = _io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>')
        zf.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
        zf.writestr("word/document.xml", '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>Test DOCX content</w:t></w:r></w:p></w:body>'
            '</w:document>')
    return buf.getvalue()

SAMPLE_DOCX = _make_sample_docx()


@pytest.fixture
def temp_storage(tmp_path):
    """Create a temporary SQLite database for testing."""
    db_path = tmp_path / "test.db"
    storage = Storage(db_path)
    try:
        yield storage
    finally:
        storage.close()


@pytest.fixture
def test_settings(tmp_path):
    """Settings with a temporary database path."""
    settings = load_settings()
    settings.storage.db_path = str(tmp_path / "test.db")
    settings.storage.data_dir = str(tmp_path / "data")
    return settings


@pytest.fixture
def temp_session(temp_storage):
    """Create a test session and return its ID and teacher token."""
    token = "test-teacher-token"
    code = "TEST01"
    sid = temp_storage.create_session("Test Session", token, code, "en", "bn")
    return {"session_id": sid, "teacher_token": token, "code": code}


class TestFormatDetection:
    """Test file format detection via magic bytes."""

    def test_detect_pdf(self):
        assert detect_format(SAMPLE_PDF, "test.pdf") == ".pdf"

    def test_detect_png(self):
        assert detect_format(SAMPLE_PNG, "test.png") == ".png"

    def test_detect_jpg(self):
        assert detect_format(SAMPLE_JPEG, "test.jpg") == ".jpg"

    def test_detect_webp(self):
        assert detect_format(SAMPLE_WEBP, "test.webp") == ".webp"

    def test_detect_docx(self):
        assert detect_format(SAMPLE_DOCX, "test.docx") == ".docx"

    def test_detect_txt_fallback(self):
        assert detect_format(b"Hello world", "test.txt") == ".txt"

    def test_detect_md_fallback(self):
        assert detect_format(b"# Hello", "test.md") == ".md"

    def test_reject_unsupported(self):
        with pytest.raises(ExamError):
            detect_format(b"test", "test.xyz")

    def test_reject_unknown_magic(self):
        with pytest.raises(ExamError):
            detect_format(b"\x00\x01\x02\x03", "test.bin")


class TestValidation:
    """Test exam paper validation."""

    def test_validate_pdf(self):
        ext = validate_exam_upload(SAMPLE_PDF, "test.pdf")
        assert ext == ".pdf"

    def test_validate_png(self):
        ext = validate_exam_upload(SAMPLE_PNG, "test.png")
        assert ext == ".png"

    def test_validate_jpg(self):
        ext = validate_exam_upload(SAMPLE_JPEG, "test.jpg")
        assert ext == ".jpg"

    def test_validate_webp(self):
        ext = validate_exam_upload(SAMPLE_WEBP, "test.webp")
        assert ext == ".webp"

    def test_validate_docx(self):
        ext = validate_exam_upload(SAMPLE_DOCX, "test.docx")
        assert ext == ".docx"

    def test_validate_txt(self):
        ext = validate_exam_upload(b"Hello world", "test.txt")
        assert ext == ".txt"

    def test_validate_md(self):
        ext = validate_exam_upload(b"# Hello", "test.md")
        assert ext == ".md"

    def test_reject_empty(self):
        with pytest.raises(ExamError, match="empty"):
            validate_exam_upload(b"", "test.pdf")

    def test_reject_too_large(self):
        large_data = b"x" * (26 * 1024 * 1024)
        with pytest.raises(ExamError, match="larger than 25 MB"):
            validate_exam_upload(large_data, "test.pdf")

    def test_reject_unsupported_ext(self):
        with pytest.raises(ExamError, match="Unsupported"):
            validate_exam_upload(b"test", "test.xyz")

    def test_zip_bomb_protection_docx(self):
        # Test that check_zip_bomb correctly reads declared sizes from ZipInfo
        # Normal DOCX should pass
        check_zip_bomb(SAMPLE_DOCX)
        
        # Test with a zip that has large declared size by creating a zip with large content
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            large_content = b"x" * (30 * 1024 * 1024)
            zf.writestr("test.xml", large_content)
        data = buf.getvalue()
        
        # This should not raise because 30MB < 200MB limit
        check_zip_bomb(data)


class TestExtractPages:
    """Test exam paper text extraction."""

    def test_extract_pdf(self):
        # Blank PDF has no extractable text, so expect error
        with pytest.raises(ExamError, match="No extractable text"):
            extract_exam_pages(SAMPLE_PDF, "test.pdf")

    def test_extract_png(self):
        paper = extract_exam_pages(SAMPLE_PNG, "test.png")
        assert paper.format == "png"
        assert len(paper.pages) == 1
        assert "Image:" in paper.pages[0]
        assert "OCR not available" in paper.pages[0]

    def test_extract_jpg(self):
        paper = extract_exam_pages(SAMPLE_JPEG, "test.jpg")
        assert paper.format == "jpg"
        assert len(paper.pages) == 1
        assert "Image:" in paper.pages[0]

    def test_extract_webp(self):
        paper = extract_exam_pages(SAMPLE_WEBP, "test.webp")
        assert paper.format == "webp"
        assert len(paper.pages) == 1
        assert "Image:" in paper.pages[0]

    def test_extract_docx(self):
        paper = extract_exam_pages(SAMPLE_DOCX, "test.docx")
        assert paper.format == "docx"
        assert len(paper.pages) == 1
        assert "Test DOCX content" in paper.pages[0]

    def test_extract_txt(self):
        paper = extract_exam_pages(b"Hello world\nLine 2", "test.txt")
        assert paper.format == "txt"
        assert len(paper.pages) == 1
        assert "Hello world" in paper.pages[0]

    def test_extract_md(self):
        paper = extract_exam_pages(b"# Heading\nContent", "test.md")
        assert paper.format == "md"
        assert len(paper.pages) == 1
        assert "Heading" in paper.pages[0]

    def test_reject_encrypted_pdf(self):
        # Create an encrypted PDF
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.encrypt("password")
        buf = _io.BytesIO()
        writer.write(buf)
        encrypted_pdf = buf.getvalue()
        
        with pytest.raises(ExamError, match="Encrypted"):
            extract_exam_pages(encrypted_pdf, "test.pdf")

    def test_reject_empty_content(self):
        # PDF with no pages
        empty_pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n2 0 obj\n<< /Type /Pages /Kids [] /Count 0 >>\nendobj\nxref\n0 3\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \ntrailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n120\n%%EOF"
        with pytest.raises(ExamError, match="No extractable text"):
            extract_exam_pages(empty_pdf, "test.pdf")


class TestExamService:
    """Test ExamService functionality."""

    def test_upload_exam_paper(self, temp_storage, test_settings, temp_session):
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        # Use DOCX which has extractable text
        paper = exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        
        assert paper["paper_id"] is not None
        assert paper["format"] == "docx"
        assert paper["original_filename"] == "exam.docx"
        assert len(paper["pages"]) >= 1

    def test_get_exam_paper(self, temp_storage, test_settings, temp_session):
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        
        assert paper is not None
        assert paper["format"] == "docx"

    def test_create_exam_session(self, temp_storage, test_settings, temp_session):
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        
        exam = exam_service.create_exam_session(sid, "Midterm Exam", 60, paper["paper_id"])
        
        assert exam.id is not None
        assert exam.session_id == sid
        assert exam.title == "Midterm Exam"
        assert exam.duration_min == 60
        assert exam.status == "lobby"
        assert exam.paper_id == paper["paper_id"]

    def test_list_exam_sessions(self, temp_storage, test_settings, temp_session):
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        
        exam1 = exam_service.create_exam_session(sid, "Exam 1", 60, paper["paper_id"])
        exam2 = exam_service.create_exam_session(sid, "Exam 2", 90, paper["paper_id"])
        
        exams = exam_service.list_exam_sessions(sid)
        
        assert len(exams) == 2
        assert exams[0].title == "Exam 1"
        assert exams[1].title == "Exam 2"

    def test_start_exam_blocked_by_internet(self, temp_storage, test_settings, temp_session):
        # Disable test mode for this test
        test_settings.server.online_probe = True
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        
        # Should fail when host has internet (not in test mode)
        with pytest.raises(ExamError, match="internet access"):
            exam_service.start_exam(sid, exam.id, host_online=True)

    def test_start_exam_allowed_in_test_mode(self, temp_storage, test_settings, temp_session):
        # Enable test mode (online_probe=False)
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        
        # Should succeed in test mode even with internet
        started = exam_service.start_exam(sid, exam.id, host_online=True)
        assert started.status == "running"
        assert started.started_at is not None
        assert started.ended_at is not None

    def test_end_exam(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        ended = exam_service.end_exam(sid, exam.id)
        assert ended.status == "ended"

    def test_submit_answer(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        # Add a student
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        # Re-fetch exam to get ended_at
        exam = exam_service.get_exam_session(sid, exam.id)
        exam_end_time = exam.ended_at
        result = exam_service.submit_answer(
            sid, exam.id, student["id"], "q1", "My answer", exam_end_time
        )
        
        assert result["answer_id"] is not None
        assert result["status"] == "submitted"

    def test_submit_answer_after_expiry(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(settings=test_settings, storage=temp_storage)
        
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 1, paper["paper_id"])  # 1 min
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        # Re-fetch exam to get updated ended_at
        exam = exam_service.get_exam_session(sid, exam.id)
        past_time = time.time() - 10
        exam.ended_at = past_time
        exam.status = "running"
        temp_storage.upsert_material(sid, f"exam_{exam.id}", exam.__dict__, status="running")
        
        with pytest.raises(ExamError, match="expired"):
            exam_service.submit_answer(
                sid, exam.id, student["id"], "q1", "My answer", exam_end_time=past_time
            )

    def test_student_internet_violation_pre_start(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        # Exam not started yet (lobby)
        
        result = exam_service.check_student_internet(
            sid, exam.id, student["id"],
            student_reports_online=True,
            exam_started=False,
            exam_ended=False,
        )
        
        assert result["allowed"] is False
        assert result["violation"]["reason"] == "internet_detected"
        assert result["violation"]["context"] == "pre_start"

    def test_student_internet_violation_during_exam(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        result = exam_service.check_student_internet(
            sid, exam.id, student["id"],
            student_reports_online=True,
            exam_started=True,
            exam_ended=False,
        )
        
        assert result["allowed"] is False
        assert result["violation"]["context"] == "during_exam"

    def test_student_internet_violation_post_end(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        exam_service.end_exam(sid, exam.id)
        
        result = exam_service.check_student_internet(
            sid, exam.id, student["id"],
            student_reports_online=True,
            exam_started=True,
            exam_ended=True,
        )
        
        assert result["allowed"] is False
        assert result["violation"]["context"] == "post_end"

    def test_student_offline_allowed(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        result = exam_service.check_student_internet(
            sid, exam.id, student["id"],
            student_reports_online=False,  # Student reports offline
            exam_started=True,
            exam_ended=False,
        )
        
        assert result["allowed"] is True
        assert result["violation"] is None

    def test_host_internet_detected_mid_exam(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        # First check - no internet
        detected = exam_service.check_host_internet(sid, exam.id, host_online=False)
        assert detected is False
        
        # Second check - host gains internet
        detected = exam_service.check_host_internet(sid, exam.id, host_online=True)
        assert detected is True
        
        # Verify audit log - the audit log uses kind like "audit_<id>" with event_type in content
        audit = exam_service.get_audit_log(sid)
        host_audit = [a for a in audit if a.get("event_type") == "exam.host_internet_detected"]
        assert len(host_audit) == 1
        assert host_audit[0]["event_type"] == "exam.host_internet_detected"
        assert host_audit[0]["data"]["exam_id"] == exam.id

    def test_get_exam_paper_for_student(self, temp_storage, test_settings, temp_session):
        test_settings.server.online_probe = False
        sid = temp_session["session_id"]
        exam_service = ExamService(test_settings, temp_storage)
        
        student = temp_storage.add_student(sid, "Alice")
        
        exam_service.upload_exam_paper(sid, SAMPLE_DOCX, "exam.docx")
        paper = exam_service.get_exam_paper(sid)
        exam = exam_service.create_exam_session(sid, "Exam", 60, paper["paper_id"])
        exam_service.start_exam(sid, exam.id, host_online=False)
        
        # Student offline - should succeed
        result = get_exam_paper_for_student(exam_service, sid, exam.id, student["id"], student_reports_online=False)
        assert "paper" in result
        assert "exam" in result
        
        # Student online during exam - should fail
        with pytest.raises(ExamError, match="Internet access detected"):
            get_exam_paper_for_student(exam_service, sid, exam.id, student["id"], student_reports_online=True)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])