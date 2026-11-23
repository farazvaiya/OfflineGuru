"""Audio capture backends abstraction.

Provides a common interface for different audio capture implementations:
- SoundDeviceCapture: Cross-platform via python-sounddevice (PortAudio)
- AreCapture: Linux-only via arecord subprocess (legacy)

The factory function create_capture() selects the appropriate backend based on
configuration and platform.
"""

from __future__ import annotations

import abc
import shlex
import subprocess
import sys
import threading
from typing import Callable

import numpy as np

SAMPLE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000


class AudioCapture(abc.ABC):
    """Abstract base class for audio capture backends."""

    @abc.abstractmethod
    def start(self, callback: Callable[[np.ndarray], None]) -> None:
        """Start capturing audio, calling callback with float32 mono frames."""
        ...

    @abc.abstractmethod
    def stop(self) -> None:
        """Stop capturing audio."""
        ...

    @abc.abstractmethod
    def is_running(self) -> bool:
        """Return True if capture is active."""
        ...


class SoundDeviceCapture(AudioCapture):
    """Cross-platform audio capture using python-sounddevice (PortAudio)."""

    def __init__(self, device: str | int = "default", sample_rate: int = SAMPLE_RATE):
        self._device = device
        self._sample_rate = sample_rate
        self._stream = None
        self._callback: Callable[[np.ndarray], None] | None = None
        self._lock = threading.Lock()

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        if status:
            # Log but don't raise - audio glitches happen
            import logging
            logging.getLogger(__name__).warning("Audio callback status: %s", status)
        if self._callback is not None:
            # indata is (frames, channels), we want mono float32
            mono = indata[:, 0] if indata.ndim > 1 else indata
            self._callback(mono.astype(np.float32, copy=False))

    def start(self, callback: Callable[[np.ndarray], None]) -> None:
        import sounddevice as sd

        with self._lock:
            if self._stream is not None:
                return
            self._callback = callback
            self._stream = sd.InputStream(
                device=self._device,
                samplerate=self._sample_rate,
                channels=1,
                dtype="float32",
                callback=self._audio_callback,
                blocksize=FRAME_SAMPLES,
            )
            self._stream.start()

    def stop(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
                self._stream = None
            self._callback = None

    def is_running(self) -> bool:
        with self._lock:
            return self._stream is not None and not self._stream.closed


class AreCapture(AudioCapture):
    """Linux-only audio capture via arecord subprocess (legacy backend)."""

    def __init__(self, device: str = "default", sample_rate: int = SAMPLE_RATE):
        self._device = device
        self._sample_rate = sample_rate
        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._callback: Callable[[np.ndarray], None] | None = None
        self._running = threading.Event()
        self._lock = threading.Lock()

    def _reader(self) -> None:
        assert self._proc is not None
        stdout = self._proc.stdout
        if stdout is None:
            return
        while self._running.is_set():
            chunk = stdout.read(FRAME_SAMPLES * 2)  # 2 bytes per sample (int16)
            if not chunk:
                break
            if len(chunk) < FRAME_SAMPLES * 2:
                # Pad if needed
                chunk = chunk.ljust(FRAME_SAMPLES * 2, b"\x00")
            # Convert int16 to float32
            audio = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
            if self._callback is not None:
                self._callback(audio)

    def start(self, callback: Callable[[np.ndarray], None]) -> None:
        with self._lock:
            if self._running.is_set():
                return
            self._callback = callback
            cmd = [
                "arecord",
                "-D", self._device,
                "-f", "S16_LE",
                "-r", str(self._sample_rate),
                "-c", "1",
                "-t", "raw",
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=FRAME_SAMPLES * 2,
            )
            self._running.set()
            self._thread = threading.Thread(target=self._reader, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            if not self._running.is_set():
                return
            self._running.clear()
            if self._proc is not None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait()
                self._proc = None
            if self._thread is not None:
                self._thread.join(timeout=2)
                self._thread = None
            self._callback = None

    def is_running(self) -> bool:
        return self._running.is_set()


def create_capture(device: str = "default", sample_rate: int = SAMPLE_RATE, backend: str = "auto") -> AudioCapture:
    """Factory function to create an audio capture backend.

    Args:
        device: Audio device identifier (passed to backend)
        sample_rate: Sample rate in Hz
        backend: "auto" | "sounddevice" | "arecord"
            - "auto": sounddevice on Windows/macOS, arecord on Linux
            - "sounddevice": Force python-sounddevice (PortAudio)
            - "arecord": Force arecord subprocess (Linux only)

    Returns:
        AudioCapture instance
    """
    if backend == "sounddevice":
        return SoundDeviceCapture(device, sample_rate)
    if backend == "arecord":
        if sys.platform != "linux":
            raise RuntimeError("arecord backend only available on Linux")
        return AreCapture(device, sample_rate)

    # Auto mode
    if sys.platform == "linux":
        return AreCapture(device, sample_rate)
    return SoundDeviceCapture(device, sample_rate)