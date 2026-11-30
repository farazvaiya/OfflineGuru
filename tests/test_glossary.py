"""Tests for glossary post-processor, language pair registry, and push-to-talk."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from guru.audio import PushToTalkCapture
from guru.audio_backends import AreCapture, SoundDeviceCapture, create_capture
from guru.bilingual import LanguagePairRegistry
from guru.config import Settings
from guru.storage import Storage
from guru.translate import GlossaryPostProcessor


def test_glossary_post_processor_basic():
    """Test GlossaryPostProcessor compiles patterns and applies corrections."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = Path(f.name)
    storage = Storage(db_path)
    try:
        sid = storage.create_session("Test", "tok", "TEST01", "en", "bn")
        # Add glossary entries
        entries = [
            {"source": "sunlight", "en": "sunlight", "bn": "সূর্যালোক"},
            {"source": "respiration", "en": "respiration", "bn": "শ্বসন"},
        ]
        storage.upsert_glossary(sid, entries)

        processor = GlossaryPostProcessor(storage, sid)

        # Test EN correction
        result = processor.process("The plant uses sunlight for energy", "en")
        assert "sunlight" in result
        assert "সূর্যালোক" not in result  # EN target keeps EN term

        # Test BN correction
        result = processor.process("প্ল্যান্ট সূর্যালোক ব্যবহার করে", "bn")
        assert "সূর্যালোক" in result

        # Test case insensitivity
        result = processor.process("SUNLIGHT and sunlight", "bn")
        assert result.count("সূর্যালোক") == 2

        # Test word boundaries
        result = processor.process("sunlighting is not sunlight", "bn")
        # Only "sunlight" as whole word should be replaced
        assert "সূর্যালোকing" not in result
        assert "সূর্যালোক" in result
    finally:
        storage.close()
        db_path.unlink(missing_ok=True)


def test_glossary_post_processor_reload():
    """Test reload picks up new glossary entries."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = Path(f.name)
    storage = Storage(db_path)
    try:
        sid = storage.create_session("Test", "tok", "TEST01", "en", "bn")
        processor = GlossaryPostProcessor(storage, sid)

        # Initially empty
        result = processor.process("glucose test", "bn")
        assert result == "glucose test"

        # Add glossary
        entries = [{"source": "glucose", "en": "glucose", "bn": "গ্লুকোজ"}]
        storage.upsert_glossary(sid, entries)
        processor.reload()

        result = processor.process("glucose test", "bn")
        assert "গ্লুকোজ" in result
    finally:
        storage.close()
        db_path.unlink(missing_ok=True)


def test_glossary_post_processor_empty():
    """Test processor with no glossary returns text unchanged."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = Path(f.name)
    storage = Storage(db_path)
    try:
        sid = storage.create_session("Test", "tok", "TEST01", "en", "bn")
        processor = GlossaryPostProcessor(storage, sid)

        result = processor.process("any text here", "bn")
        assert result == "any text here"
    finally:
        storage.close()
        db_path.unlink(missing_ok=True)


def test_language_pair_registry_default_pairs():
    """Test LanguagePairRegistry registers EN↔BN pairs."""
    settings = Settings()
    registry = LanguagePairRegistry(settings)

    pairs = registry.list_supported_pairs()
    assert ("en", "bn") in pairs
    assert ("bn", "en") in pairs

    # Check config for EN→BN
    en_bn = registry.get_pair_config("en", "bn")
    assert en_bn is not None
    assert en_bn["source"] == "en"
    assert en_bn["target"] == "bn"
    assert en_bn["backend"] == "marian"

    # Check config for BN→EN
    bn_en = registry.get_pair_config("bn", "en")
    assert bn_en is not None
    assert bn_en["source"] == "bn"
    assert bn_en["target"] == "en"


def test_language_pair_registry_custom_pair():
    """Test registering a custom language pair."""
    settings = Settings()
    registry = LanguagePairRegistry(settings)

    registry.register_pair(
        source="es",
        target="en",
        model_dir="models/opus-es-en-ct2",
        tokenizer_dir="models/opus-es-en-src",
        backend="marian",
    )

    pairs = registry.list_supported_pairs()
    assert ("es", "en") in pairs

    config = registry.get_pair_config("es", "en")
    assert config["source"] == "es"
    assert config["target"] == "en"
    assert config["backend"] == "marian"


def test_language_pair_registry_availability(tmp_path):
    """Test is_pair_available checks local model existence.

    Uses a temporary model directory so the result does not depend on whether
    this host happens to have the real offline model packs installed.
    """
    settings = Settings()
    registry = LanguagePairRegistry(settings)

    # Point the EN->BN pair at an empty directory: no model.bin -> unavailable.
    settings.translate.enabled = True
    settings.translate.model_dir = str(tmp_path / "missing-model")
    registry.register_pair(
        source="en",
        target="bn",
        model_dir=settings.translate.model_dir,
        backend="marian",
    )
    assert registry.is_pair_available("en", "bn") is False

    # Once the local model file exists, the pair becomes available.
    model_dir = tmp_path / "present-model"
    model_dir.mkdir()
    (model_dir / "model.bin").write_bytes(b"stub")
    registry.register_pair(
        source="en",
        target="bn",
        model_dir=str(model_dir),
        backend="marian",
    )
    assert registry.is_pair_available("en", "bn") is True

    # With translation disabled, the pair is always considered usable.
    settings.translate.enabled = False
    assert registry.is_pair_available("en", "bn") is True


def test_language_pair_registry_fallback():
    """Test fallback when primary model missing."""
    settings = Settings()
    registry = LanguagePairRegistry(settings)
    settings.translate.enabled = True

    # No models available, fallback should return None
    fallback = registry.get_fallback_pair("en", "bn")
    assert fallback is None


def test_push_to_talk_capture():
    """Test PushToTalkCapture gates audio correctly."""
    # Use a mock backend since we can't use real sounddevice in tests
    class MockCapture:
        def __init__(self):
            self.started = False
            self.stopped = False
            self.callback = None

        def start(self, callback):
            self.started = True
            self.callback = callback

        def stop(self):
            self.stopped = True

        def is_running(self):
            return self.started and not self.stopped

    mock = MockCapture()
    pt = PushToTalkCapture(mock)

    received = []

    def callback(audio):
        received.append(audio)

    pt.start(callback)
    assert mock.started is True

    # Not active yet, should not forward
    import numpy as np
    audio = np.ones(320, dtype=np.float32)
    if mock.callback:
        mock.callback(audio)
    assert len(received) == 0

    # Press - now active
    pt.press()
    assert pt.is_active is True
    if mock.callback:
        mock.callback(audio)
    assert len(received) == 1

    # Release - not active
    pt.release()
    assert pt.is_active is False
    if mock.callback:
        mock.callback(audio)
    assert len(received) == 1  # No new audio received

    pt.stop()
    assert mock.stopped is True


def test_create_capture_factory():
    """Test create_capture factory returns correct backend."""
    # Test auto mode (should return AreCapture on Linux)
    cap = create_capture(backend="auto")
    assert cap is not None
    cap.stop()

    # Test explicit sounddevice
    cap = create_capture(backend="sounddevice")
    assert isinstance(cap, SoundDeviceCapture)
    cap.stop()

    # Test explicit arecord
    cap = create_capture(backend="arecord")
    assert isinstance(cap, AreCapture)
    cap.stop()


def test_pipeline_batch_glossary_correction():
    """Test apply_batch_glossary_correction updates existing segments."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = Path(f.name)
    storage = Storage(db_path)
    try:
        sid = storage.create_session("Test", "tok", "TEST01", "en", "bn")
        # Add some segments
        storage.add_segment(sid, seq=1, start_s=0.0, end_s=1.0,
                           en="The plant uses sunlight", bn="",
                           source_language="en", target_language="bn",
                           source_text="The plant uses sunlight",
                           translated_text="The plant uses sunlight")
        storage.add_segment(sid, seq=2, start_s=1.0, end_s=2.0,
                           en="Respiration happens", bn="",
                           source_language="en", target_language="bn",
                           source_text="Respiration happens",
                           translated_text="Respiration happens")

        # Add glossary
        entries = [
            {"source": "sunlight", "en": "sunlight", "bn": "সূর্যালোক"},
            {"source": "respiration", "en": "respiration", "bn": "শ্বসন"},
        ]
        storage.upsert_glossary(sid, entries)

        # Create pipeline with mock components
        from guru.bus import EventBus
        from guru.config import Settings
        from guru.pipeline import ClassroomPipeline

        settings = Settings()
        settings.translate.glossary_enabled = True
        bus = EventBus()
        # Mock ASR/Translator/TTS
        class MockASR:
            def load(self): pass
            def load_for(self, lang): pass
            @property
            def available(self): return True

        class MockTranslator:
            def load(self): pass
            def load_direction(self, s, t): pass
            @property
            def available(self): return True
            def translate_for(self, text, s, t):
                from guru.translate import Translation
                return Translation(source=text, text=text, latency_ms=10.0)

        class MockTTS:
            def load(self): pass
            def load_for(self, lang): pass
            @property
            def available(self): return True
            def synthesize(self, text): return b"fake", 10.0

        pipeline = ClassroomPipeline(settings, bus, storage, MockASR(), MockTranslator(), MockTTS())
        pipeline.session_id = sid
        # Initialize glossary processor
        pipeline._glossary_processor = GlossaryPostProcessor(storage, sid)

        # Apply batch correction
        updated = pipeline.apply_batch_glossary_correction()
        assert updated == 2

        # Verify segments updated
        segments = storage.list_segments(sid)
        assert "সূর্যালোক" in segments[0]["translated_text"]
        assert "শ্বসন" in segments[1]["translated_text"]
    finally:
        storage.close()
        db_path.unlink(missing_ok=True)


def test_pipeline_reload_glossary():
    """Test reload_glossary updates processor and hotwords."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = Path(f.name)
    storage = Storage(db_path)
    try:
        sid = storage.create_session("Test", "tok", "TEST01", "en", "bn")

        from guru.bus import EventBus
        from guru.config import Settings
        from guru.pipeline import ClassroomPipeline

        settings = Settings()
        settings.translate.glossary_enabled = True
        bus = EventBus()

        class MockASR:
            def __init__(self):
                self.cfg = type('obj', (object,), {'hotwords': ''})()
            def load(self): pass
            def load_for(self, lang): pass
            @property
            def available(self): return True

        class MockTranslator:
            def load(self): pass
            def load_direction(self, s, t): pass
            @property
            def available(self): return True
            def translate_for(self, text, s, t):
                from guru.translate import Translation
                return Translation(source=text, text=text, latency_ms=10.0)

        class MockTTS:
            def load(self): pass
            def load_for(self, lang): pass
            @property
            def available(self): return True
            def synthesize(self, text): return b"fake", 10.0

        pipeline = ClassroomPipeline(settings, bus, storage, MockASR(), MockTranslator(), MockTTS())
        pipeline.session_id = sid
        pipeline._glossary_processor = GlossaryPostProcessor(storage, sid)

        # Add glossary after pipeline created
        entries = [{"source": "glucose", "en": "glucose", "bn": "গ্লুকোজ"}]
        storage.upsert_glossary(sid, entries)

        # Reload should pick up new entry
        pipeline.reload_glossary()

        # Verify hotwords updated
        assert "glucose" in pipeline.asr.cfg.hotwords

        # Verify processor works
        result = pipeline._glossary_processor.process("glucose test", "bn")
        assert "গ্লুকোজ" in result
    finally:
        storage.close()
        db_path.unlink(missing_ok=True)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])