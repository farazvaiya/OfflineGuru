"""Pytest fixtures for OfflineGuru test suite.

Session-scoped model loading, temp DB per test, demo WAV fixture.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# Set offline environment before any model imports
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
os.environ["GURU_SERVER__ONLINE_PROBE"] = "false"

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def test_models():
    """Load real models once per test session.

    This fixture loads ASR, MT, and TTS models. It's session-scoped
    so models are loaded only once for the entire test run.
    """
    from guru.config import load_settings
    from guru.asr import WhisperAsr
    from guru.translate import MarianTranslator
    from guru.tts import PiperTts

    settings = load_settings()
    missing = []
    for label, path in (
        ("ASR", settings.asr.model_dir),
        ("translation", settings.translate.model_dir),
        ("TTS", settings.tts.voice_onnx),
    ):
        p = settings.resolve(path)
        if not p or not p.exists():
            missing.append(f"{label}: {p}")
    if missing:
        pytest.skip(f"Offline model assets missing: {missing}")

    asr = WhisperAsr(settings)
    translator = MarianTranslator(settings)
    tts = PiperTts(settings)

    asr.load()
    translator.load()
    tts.load()

    yield {"asr": asr, "translator": translator, "tts": tts, "settings": settings}


@pytest.fixture
def temp_storage():
    """Create a temporary SQLite database for each test."""
    from guru.storage import Storage

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = Path(f.name)
    storage = Storage(db_path)
    try:
        yield storage
    finally:
        storage.close()
        db_path.unlink(missing_ok=True)


@pytest.fixture
def demo_wav():
    """Path to the demo lecture WAV file."""
    wav = ROOT / "data" / "demo" / "lecture_45s.wav"
    if not wav.is_file():
        pytest.skip(f"Demo WAV not found: {wav}")
    return wav


@pytest.fixture
def test_settings(tmp_path):
    """Settings with a temporary database path."""
    from guru.config import Settings, load_settings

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


# Pytest configuration
def pytest_configure(config):
    config.addinivalue_line("markers", "real: invokes a real, billed LLM CLI (network + cost); excluded by default")
    config.addinivalue_line("markers", "slow: marks tests as slow (deselect with '-m \"not slow\"')")
    config.addinivalue_line("markers", "integration: marks tests as integration tests")


def pytest_collection_modifyitems(config, items):
    """Auto-mark tests that use real models as 'slow'."""
    for item in items:
        if "test_models" in item.fixturenames:
            item.add_marker(pytest.mark.slow)