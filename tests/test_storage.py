"""Storage tests: CRUD, retention, migrations, metrics, glossary."""

from __future__ import annotations

import time

import pytest

from guru.storage import Storage


def test_session_crud(temp_storage: Storage):
    """Create, get, and end a session."""
    token = "teacher-token-123"
    code = "ABC123"
    sid = temp_storage.create_session("Test Class", token, code, "en", "bn")

    session = temp_storage.get_session(sid)
    assert session is not None
    assert session["title"] == "Test Class"
    assert session["code"] == code
    assert session["source_lang"] == "en"
    assert session["target_lang"] == "bn"
    assert session["status"] == "active"

    # Token verification
    assert temp_storage.teacher_token_matches(sid, token) is True
    assert temp_storage.teacher_token_matches(sid, "wrong") is False

    # End session
    temp_storage.end_session(sid)
    session = temp_storage.get_session(sid)
    assert session["status"] == "ended"
    assert session["ended_at"] is not None


def test_session_by_code(temp_storage: Storage):
    """Look up session by join code."""
    token = "teacher-token"
    code = "LOOKUP1"
    sid = temp_storage.create_session("Lookup Test", token, code, "en", "bn")

    found = temp_storage.get_session_by_code(code)
    assert found is not None
    assert found["id"] == sid

    # Wrong code returns None
    assert temp_storage.get_session_by_code("WRONG") is None

    # Ended session not returned by code lookup
    temp_storage.end_session(sid)
    assert temp_storage.get_session_by_code(code) is None


def test_segment_crud(temp_storage: Storage, temp_session: dict):
    """Add, update, and list segments."""
    sid = temp_session["session_id"]

    # Add segment
    seg = temp_storage.add_segment(
        sid,
        seq=1,
        start_s=0.0,
        end_s=5.0,
        en="Hello world",
        bn="হ্যালো ওয়ার্ল্ড",
        confidence=0.95,
        asr_ms=1200.0,
    )
    assert seg["id"] is not None
    assert seg["seq"] == 1

    # Update segment
    updated = temp_storage.update_segment(
        seg["id"],
        bn="হ্যালো বিশ্ব",
        translate_ms=150.0,
        total_ms=1350.0,
    )
    assert updated is True

    # List segments
    segments = temp_storage.list_segments(sid)
    assert len(segments) == 1
    assert segments[0]["bn"] == "হ্যালো বিশ্ব"

    # Segment count
    assert temp_storage.segment_count(sid) == 1


def test_segment_text_update(temp_storage: Storage, temp_session: dict):
    """Update segment text via convenience method."""
    sid = temp_session["session_id"]
    seg = temp_storage.add_segment(sid, seq=1, start_s=0.0, end_s=1.0, en="Test", bn="")
    ok = temp_storage.update_segment_text(seg["id"], en="Updated", bn="আপডেট")
    assert ok is True
    updated = temp_storage.get_segment(seg["id"])
    assert updated["en"] == "Updated"
    assert updated["bn"] == "আপডেট"


def test_material_crud(temp_storage: Storage, temp_session: dict):
    """Create and update materials (summary, quiz, etc.)."""
    sid = temp_session["session_id"]

    # Upsert summary
    summary_content = {"summary_bn": [{"text": "Test summary"}]}
    mid = temp_storage.upsert_material(sid, "summary", summary_content, status="draft")
    assert mid is not None

    # Get material
    material = temp_storage.get_material(sid, "summary")
    assert material is not None
    assert material["kind"] == "summary"
    assert material["content"] == summary_content
    assert material["status"] == "draft"

    # Update status
    ok = temp_storage.set_material_status(sid, "summary", "approved")
    assert ok is True
    material = temp_storage.get_material(sid, "summary")
    assert material["status"] == "approved"

    # Update content with status change
    new_content = {"summary_bn": [{"text": "Updated summary"}]}
    ok = temp_storage.set_material_status(sid, "summary", "draft", new_content)
    assert ok is True
    material = temp_storage.get_material(sid, "summary")
    assert material["content"] == new_content
    assert material["status"] == "draft"


def test_glossary_crud(temp_storage: Storage, temp_session: dict):
    """Glossary CRUD via materials table with kind='glossary'."""
    sid = temp_session["session_id"]

    # Initially empty
    assert temp_storage.get_glossary(sid) == []

    # Upsert glossary
    entries = [
        {"source": "glucose", "en": "glucose", "bn": "গ্লুকোজ"},
        {"source": "chlorophyll", "en": "chlorophyll", "bn": "ক্লোরোফিল"},
    ]
    mid = temp_storage.upsert_glossary(sid, entries)
    assert mid is not None

    # Retrieve
    glossary = temp_storage.get_glossary(sid)
    assert len(glossary) == 2
    assert glossary[0]["source"] == "glucose"
    assert glossary[1]["bn"] == "ক্লোরোফিল"

    # Update glossary
    new_entries = [
        {"source": "stomata", "en": "stomata", "bn": "স্টোমাটা"},
    ]
    temp_storage.upsert_glossary(sid, new_entries)
    glossary = temp_storage.get_glossary(sid)
    assert len(glossary) == 1
    assert glossary[0]["source"] == "stomata"


def test_student_crud(temp_storage: Storage, temp_session: dict):
    """Add and list students."""
    sid = temp_session["session_id"]

    student = temp_storage.add_student(sid, "Alice")
    assert student["id"] is not None
    assert student["name"] == "Alice"
    assert student["token"] is not None

    # Lookup by token
    found = temp_storage.student_by_token(student["token"])
    assert found is not None
    assert found["name"] == "Alice"

    # List students
    students = temp_storage.list_students(sid)
    assert len(students) == 1
    assert students[0]["name"] == "Alice"


def test_document_crud(temp_storage: Storage, temp_session: dict):
    """Add, list, and delete documents with chunks."""
    sid = temp_session["session_id"]

    chunks = [
        {"page": 1, "text": "Photosynthesis converts light energy.", "text_bn": "ফটোসিনথেসিস আলোর শক্তি রূপান্তর করে।"},
        {"page": 2, "text": "Chlorophyll is the green pigment.", "text_bn": "ক্লোরোফিল হলো সবুজ রঞ্জক।"},
    ]
    doc, created = temp_storage.add_document(
        sid, "biology.pdf", "pdf", "sha256hash123", 2, chunks
    )
    assert created is True
    assert doc["name"] == "biology.pdf"
    assert doc["pages"] == 2

    # Duplicate upload returns existing
    doc2, created2 = temp_storage.add_document(
        sid, "biology.pdf", "pdf", "sha256hash123", 2, chunks
    )
    assert created2 is False
    assert doc2["id"] == doc["id"]

    # List documents
    docs = temp_storage.list_documents(sid)
    assert len(docs) == 1
    assert docs[0]["chunks"] == 2

    # Document chunks for retrieval
    all_chunks = temp_storage.document_chunks(sid)
    assert len(all_chunks) == 2
    assert all_chunks[0]["text_bn"] == "ফটোসিনথেসিস আলোর শক্তি রূপান্তর করে।"

    # Delete document
    deleted = temp_storage.delete_document(sid, doc["id"])
    assert deleted == 1
    assert temp_storage.list_documents(sid) == []


def test_metrics(temp_storage: Storage, temp_session: dict):
    """Record and summarize metrics."""
    sid = temp_session["session_id"]

    # Record metrics
    temp_storage.record_metrics([
        ("asr_ms", 1200.0),
        ("asr_ms", 1300.0),
        ("translate_ms", 180.0),
    ], sid)

    # Summarize
    summary = temp_storage.metric_summary("asr_ms", sid)
    assert summary["count"] == 2
    assert summary["mean"] == 1250.0
    # p50 of [1200, 1300] is 1200 (index 0 at 50th percentile)
    assert summary["p50"] == 1200.0

    # Global summary (no session filter)
    global_summary = temp_storage.metric_summary("asr_ms")
    assert global_summary["count"] == 2


def test_retention_purge(temp_storage: Storage):
    """Retention purges old ended sessions."""
    # Create old ended session
    old_sid = temp_storage.create_session("Old Class", "token1", "OLD01", "en", "bn")
    temp_storage.end_session(old_sid)
    # Manually set created_at to 100 days ago
    with temp_storage._lock:
        temp_storage._conn.execute(
            "UPDATE sessions SET created_at=? WHERE id=?", (time.time() - 100 * 86400, old_sid)
        )
        temp_storage._conn.commit()

    # Create recent active session
    new_sid = temp_storage.create_session("New Class", "token2", "NEW01", "en", "bn")

    # Purge older than 90 days
    purged = temp_storage.purge_older_than(90, temp_storage.path.parent / "audio")
    assert old_sid in purged
    assert new_sid not in purged

    # Old session gone
    assert temp_storage.get_session(old_sid) is None
    # New session remains
    assert temp_storage.get_session(new_sid) is not None


def test_purge_session(temp_storage: Storage, temp_session: dict):
    """Purge a specific session and its data."""
    sid = temp_session["session_id"]
    temp_storage.add_segment(sid, seq=1, start_s=0.0, end_s=1.0, en="Test", bn="")
    temp_storage.upsert_material(sid, "summary", {"summary_bn": []})

    counts = temp_storage.purge_session(sid, temp_storage.path.parent / "audio")
    assert counts["sessions"] == 1
    assert counts["segments"] == 1
    assert counts["materials"] == 1

    assert temp_storage.get_session(sid) is None


def test_export_session(temp_storage: Storage, temp_session: dict):
    """Export session as JSON bundle."""
    sid = temp_session["session_id"]
    temp_storage.add_segment(sid, seq=1, start_s=0.0, end_s=1.0, en="Test", bn="")
    temp_storage.upsert_material(sid, "summary", {"summary_bn": [{"text": "Summary"}]})

    bundle = temp_storage.export_session(sid)
    assert bundle["session"]["id"] == sid
    assert len(bundle["segments"]) == 1
    assert bundle["summary"]["content"]["summary_bn"][0]["text"] == "Summary"


def test_migrations_token_hash(temp_storage: Storage):
    """Token hash migration runs on init."""
    # The migration runs in __init__; verify columns exist
    with temp_storage._lock:
        cols = {r["name"] for r in temp_storage._conn.execute("PRAGMA table_info(sessions)")}
        assert "teacher_token_hash" in cols
        cols = {r["name"] for r in temp_storage._conn.execute("PRAGMA table_info(students)")}
        assert "token_hash" in cols


def test_migrations_segment_columns(temp_storage: Storage):
    """Segment real-time columns migration."""
    with temp_storage._lock:
        cols = {r["name"] for r in temp_storage._conn.execute("PRAGMA table_info(segments)")}
        for col in ("audio_status", "segment_status", "translation_at",
                    "source_language", "target_language", "source_text", "translated_text"):
            assert col in cols


def test_migrations_document_columns(temp_storage: Storage):
    """Doc chunks text_bn column migration."""
    with temp_storage._lock:
        cols = {r["name"] for r in temp_storage._conn.execute("PRAGMA table_info(doc_chunks)")}
        assert "text_bn" in cols