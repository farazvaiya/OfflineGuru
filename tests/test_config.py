"""Configuration tests: TOML load, env override, path resolution, new fields."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from guru.config import load_settings, Settings, AsrConfig, TranslateConfig, EducationConfig, AudioConfig


def test_default_settings():
    """Default settings load without TOML."""
    settings = Settings()
    assert settings.asr.model_dir == "models/whisper-base"
    assert settings.translate.backend == "marian"
    assert settings.translate.glossary_enabled is True
    assert settings.asr.cuda is False
    assert settings.asr.cuda_compute_type == "float16"
    assert settings.education.synonym_grading_enabled is True
    assert settings.education.wordnet_data_dir == "data/glossary/nltk_data"
    assert settings.audio.backend == "auto"


def test_toml_load(tmp_path: Path):
    """Load settings from TOML file."""
    toml_content = """
[asr]
model_dir = "custom/whisper"
cuda = true

[translate]
backend = "nllb"
glossary_enabled = false

[education]
synonym_grading_enabled = false

[audio]
backend = "sounddevice"
"""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".toml", delete=False) as f:
        f.write(toml_content)
        toml_path = Path(f.name)

    try:
        settings = load_settings(toml_path)
        assert settings.asr.model_dir == "custom/whisper"
        assert settings.asr.cuda is True
        assert settings.translate.backend == "nllb"
        assert settings.translate.glossary_enabled is False
        assert settings.education.synonym_grading_enabled is False
        assert settings.audio.backend == "sounddevice"
    finally:
        toml_path.unlink()


def test_env_override(monkeypatch):
    """Environment variables override TOML and defaults."""
    monkeypatch.setenv("GURU_ASR__MODEL_DIR", "/env/whisper")
    monkeypatch.setenv("GURU_ASR__CUDA", "1")
    monkeypatch.setenv("GURU_TRANSLATE__BACKEND", "nllb")
    monkeypatch.setenv("GURU_TRANSLATE__GLOSSARY_ENABLED", "false")
    monkeypatch.setenv("GURU_EDUCATION__SYNONYM_GRADING_ENABLED", "false")
    monkeypatch.setenv("GURU_AUDIO__BACKEND", "arecord")

    # Use load_settings() which applies env overrides
    settings = load_settings()
    # Env overrides apply to default Settings (no TOML loaded in this test)
    assert settings.asr.model_dir == "/env/whisper"
    assert settings.asr.cuda is True
    assert settings.translate.backend == "nllb"
    assert settings.translate.glossary_enabled is False
    assert settings.education.synonym_grading_enabled is False
    assert settings.audio.backend == "arecord"


def test_nested_env_override(monkeypatch):
    """Nested env vars like GURU_SERVER__PORT work."""
    monkeypatch.setenv("GURU_SERVER__PORT", "9000")
    monkeypatch.setenv("GURU_SERVER__HOST", "127.0.0.1")

    # Use load_settings() which applies env overrides
    settings = load_settings()
    assert settings.server.port == 9000
    assert settings.server.host == "127.0.0.1"


def test_path_resolution():
    """Relative paths resolve against project root."""
    settings = Settings()
    # Default model_dir is relative
    resolved = settings.resolve(settings.asr.model_dir)
    assert resolved.is_absolute()
    assert resolved.name == "whisper-base"

    # Absolute paths pass through
    abs_path = "/absolute/path"
    resolved = settings.resolve(abs_path)
    assert resolved == Path(abs_path)

    # None returns None
    assert settings.resolve(None) is None


def test_asr_config_new_fields():
    """AsrConfig has CUDA fields."""
    cfg = AsrConfig()
    assert hasattr(cfg, "cuda")
    assert hasattr(cfg, "cuda_compute_type")
    assert cfg.cuda is False
    assert cfg.cuda_compute_type == "float16"

    # Can be overridden
    cfg2 = AsrConfig(cuda=True, cuda_compute_type="int8_float16")
    assert cfg2.cuda is True
    assert cfg2.cuda_compute_type == "int8_float16"


def test_translate_config_glossary():
    """TranslateConfig has glossary_enabled."""
    cfg = TranslateConfig()
    assert hasattr(cfg, "glossary_enabled")
    assert cfg.glossary_enabled is True


def test_education_config_synonym():
    """EducationConfig has synonym grading fields."""
    cfg = EducationConfig()
    assert hasattr(cfg, "synonym_grading_enabled")
    assert hasattr(cfg, "wordnet_data_dir")
    assert cfg.synonym_grading_enabled is True
    assert cfg.wordnet_data_dir == "data/glossary/nltk_data"


def test_audio_config_backend():
    """AudioConfig has backend field."""
    cfg = AudioConfig()
    assert hasattr(cfg, "backend")
    assert cfg.backend == "auto"

    cfg2 = AudioConfig(backend="sounddevice")
    assert cfg2.backend == "sounddevice"


def test_settings_dataclass_structure():
    """Settings contains all config sections."""
    settings = Settings()
    assert isinstance(settings.asr, AsrConfig)
    assert isinstance(settings.translate, TranslateConfig)
    assert isinstance(settings.tts, TtsConfig)
    assert isinstance(settings.education, EducationConfig)
    assert isinstance(settings.server, ServerConfig)
    assert isinstance(settings.storage, StorageConfig)
    assert isinstance(settings.audio, AudioConfig)


# Need to import these for the test above
from guru.config import TtsConfig, ServerConfig, StorageConfig