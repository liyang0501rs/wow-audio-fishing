"""Shared live audio pipeline for macOS and Windows playback capture.

Capture lifetimes are owned by the worker thread, with a bounded join on close.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math
import platform
import queue
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

import numpy as np

from .detection import AudioChunk

if TYPE_CHECKING:
    from .macos_audio import CaptureApp


class AudioError(RuntimeError):
    """Input selection, capture, backlog, or stream health failure."""


class AudioCancelled(AudioError):
    """A stop request interrupted opening or reading a source."""


@dataclass(frozen=True)
class AudioDevice:
    id: str
    name: str
    channels: int


@dataclass(frozen=True)
class _Capture:
    name: str
    rate: int
    read: Callable[[], tuple[np.ndarray, float] | None]


def _select_device(devices: list[AudioDevice], selector: str, hint: str) -> AudioDevice:
    requested = selector.casefold()
    exact = [d for d in devices if requested in (d.id.casefold(), d.name.casefold())]
    matches = exact or [d for d in devices if requested in d.name.casefold()]
    if len(matches) != 1:
        names = ", ".join(f"{d.name} [{d.id}]" for d in matches or devices) or "无"
        reason = "匹配不唯一" if matches else "没有找到"
        raise AudioError(f"{selector!r}：{reason}（{names}）。{hint}")
    return matches[0]


class _StreamingResampler:
    """Linear interpolator with integer-rational phase across arbitrary blocks.

    The previous input sample is retained for interpolation across the boundary.
    Output index k always maps to input k * src_rate / dst_rate, independently
    of capture block lengths. It adds at most one input sample of lookahead.
    """

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        self.src_rate = src_rate
        self.dst_rate = dst_rate
        self._received = 0
        self._next_output = 0
        self._last: np.ndarray | None = None

    def process(self, samples: np.ndarray) -> np.ndarray:
        data = np.asarray(samples, dtype=np.float32)
        if data.ndim != 1 or not np.all(np.isfinite(data)):
            raise AudioError("Capture returned invalid mono samples")
        if not len(data):
            return np.empty(0, dtype=np.float32)
        if self._last is None:
            start = self._received
            joined = data
        else:
            start = self._received - 1
            joined = np.concatenate((self._last, data))
        end = self._received + len(data) - 1
        last_output = (end * self.dst_rate) // self.src_rate
        indexes = np.arange(self._next_output, last_output + 1, dtype=np.int64)
        numerators = indexes * self.src_rate
        left = numerators // self.dst_rate - start
        fraction = (numerators % self.dst_rate).astype(np.float64) / self.dst_rate
        right = np.minimum(left + 1, len(joined) - 1)
        values = joined[left] * (1.0 - fraction) + joined[right] * fraction
        self._next_output = last_output + 1
        self._received += len(data)
        self._last = data[-1:].copy()
        return values.astype(np.float32)


def _positive(value: float, name: str) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be positive and finite")
    return float(value)


class LiveAudioSource:
    """Bounded, non-replaying live capture source.

    A queue overflow, invalid/empty frame, failed device, or read timeout poisons
    the source permanently: old queued audio is discarded and subsequent reads
    raise AudioError. Digital silence is valid audio, not a stream failure.
    """

    def __init__(
        self,
        sample_rate: int = 22050,
        block_seconds: float = 0.1,
        read_timeout: float = 3.0,
        queue_seconds: float = 2.0,
        *,
        windows_device: str = "default",
        mac_app: CaptureApp | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        if not isinstance(windows_device, str) or not windows_device.strip():
            raise ValueError("windows_device must be 'default', a loopback name, or its index")
        if isinstance(sample_rate, bool) or not isinstance(sample_rate, (int, np.integer)) or sample_rate <= 0:
            raise ValueError("sample_rate must be a positive integer")
        self.windows_device = windows_device
        self.mac_app = mac_app
        self.sample_rate = int(sample_rate)
        self.block_seconds = _positive(block_seconds, "block_seconds")
        self.read_timeout = _positive(read_timeout, "read_timeout")
        self.queue_seconds = _positive(queue_seconds, "queue_seconds")
        self._queue: queue.Queue[AudioChunk] = queue.Queue(maxsize=max(1, math.ceil(self.queue_seconds / self.block_seconds)))
        self._stop = threading.Event()
        self._cancel = cancel
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._error: AudioError | None = None
        self._closed = False
        self._idle = False
        self._last_frame = -math.inf
        self._name = mac_app.name if mac_app is not None else windows_device

    @property
    def name(self) -> str:
        return self._name

    def _clear_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _fail(self, error: AudioError) -> None:
        with self._lock:
            if self._error is None:
                self._error = error
        self._stop.set()
        self._clear_queue()
        self._ready.set()

    def _check(self) -> None:
        if self._error is not None:
            raise self._error
        if self._cancel is not None and self._cancel.is_set():
            raise AudioCancelled("已停止采音")
        if self._closed:
            raise AudioError("Audio source is closed")

    @property
    def failed(self) -> bool:
        return self._error is not None

    def prepare(self) -> None:
        """Open asynchronously for the floating button; discard audio until activated."""
        self._idle = True
        self._launch()

    @contextmanager
    def session(self, cancel: threading.Event):
        """Give one fishing session fresh audio without tying the driver to its stop flag."""
        self._cancel = cancel
        try:
            self._start()
            with self._lock:
                self._clear_queue()
                self._idle = False
                fresh = time.monotonic() - self._last_frame <= min(2 * self.block_seconds, self.read_timeout)
            if not fresh:
                self.read()  # Cold or stalled: require a real frame before the first cast.
            self._check()
            yield self
        finally:
            with self._lock:
                self._idle = True
                self._clear_queue()
                self._cancel = None

    def _launch(self) -> None:
        self._check()
        self._open_timeout = self.read_timeout
        if self._thread is None:
            system = platform.system()
            if system == "Windows":
                from .wasapi import open_loopback
                capture = open_loopback(self.windows_device, self.block_seconds, self._stop)
            elif system == "Darwin":
                if self.mac_app is None:
                    raise AudioError("Core Audio Tap 需要指定采音应用")
                from .macos_audio import TAP_START_TIMEOUT, open_app_tap
                self._open_timeout = TAP_START_TIMEOUT
                capture = open_app_tap(self.mac_app, self.block_seconds, self._stop)
            else:
                raise AudioError("实时采音仅支持 macOS 或 Windows；可用 WAV 离线识别")
            self._thread = threading.Thread(target=self._produce, args=(capture,), name="uu-fishing-audio", daemon=True)
            self._thread.start()

    def _start(self) -> None:
        if self._thread is None:
            self._launch()
        self._check()
        deadline = time.monotonic() + self._open_timeout
        while not self._ready.wait(min(0.05, max(0.0, deadline - time.monotonic()))):
            self._check()
            if time.monotonic() >= deadline:
                self._fail(AudioError(f"Audio input did not open within {self._open_timeout:g} seconds"))
                break
        self._check()

    def _produce(self, capture: Any) -> None:
        try:
            with capture as raw:
                self._name = raw.name
                resampler = _StreamingResampler(raw.rate, self.sample_rate)
                self._ready.set()
                while not self._stop.is_set():
                    frame = raw.read()
                    if self._stop.is_set():
                        break
                    if frame is None:
                        raise AudioError("采音流意外结束")
                    samples_in, captured_at = frame
                    captured = np.asarray(samples_in, dtype=np.float32)
                    if captured.ndim == 2 and captured.shape[1] > 0:
                        captured = captured.mean(axis=1, dtype=np.float64).astype(np.float32)
                    if captured.ndim != 1 or not captured.size or not np.all(np.isfinite(captured)):
                        raise AudioError("Audio input returned an empty or invalid frame (stream disconnected)")
                    with self._lock:
                        self._last_frame = captured_at
                        if self._idle:
                            continue
                    samples = resampler.process(captured)
                    if not samples.size:
                        continue
                    chunk = AudioChunk(samples=samples, sample_rate=self.sample_rate, t_end=captured_at)
                    with self._lock:
                        if not self._idle:
                            try:
                                self._queue.put_nowait(chunk)
                            except queue.Full as exc:
                                raise AudioError("Audio capture queue overflowed; refusing stale audio (restart capture)") from exc
        except Exception as exc:
            if not self._stop.is_set():
                self._fail(exc if isinstance(exc, AudioError) else AudioError(f"Audio capture failed: {exc}"))
        finally:
            self._ready.set()

    def __enter__(self) -> "LiveAudioSource":
        try:
            self._start()
        except Exception:
            try:
                self.close()
            except AudioError:
                pass
            raise
        return self

    def read(self, timeout: float | None = None) -> AudioChunk:
        """Read fresh audio; timeout is a fatal stream-health failure, not silence."""
        chunk = self._read(timeout, None)
        assert chunk is not None
        return chunk

    def read_until(self, wake_at: float) -> AudioChunk | None:
        """A scheduled recast can fall between frames; the timer isn't a stream error."""
        return self._read(None, wake_at)

    def _read(self, timeout: float | None, wake_at: float | None) -> AudioChunk | None:
        self._start()
        wait = self.read_timeout if timeout is None else float(timeout)
        if not math.isfinite(wait) or wait < 0:
            raise ValueError("timeout must be nonnegative and finite")
        deadline = time.monotonic() + wait
        while True:
            self._check()
            now = time.monotonic()
            if wake_at is not None and now >= wake_at and wake_at < deadline:
                return None
            try:
                chunk = self._queue.get_nowait()
            except queue.Empty:
                remaining = (deadline if wake_at is None else min(deadline, wake_at)) - now
                if remaining <= 0:
                    self._fail(AudioError(f"Audio input stalled: no frame within {wait:g} seconds"))
                    self._check()
                try:
                    chunk = self._queue.get(timeout=min(remaining, 0.05))
                except queue.Empty:
                    continue
            self._check()
            return chunk

    def flush(self) -> None:
        """Discard queued chunks only; never reset/resample/reopen the stream."""
        self._check()
        self._clear_queue()

    def close(self) -> None:
        self._closed = True
        self._stop.set()
        self._clear_queue()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            timeout = min(self.read_timeout, 1.0)
            thread.join(timeout=timeout)
            if thread.is_alive():
                raise AudioError(f"Audio capture did not stop within {timeout:g} seconds; the input driver is blocked (source closed)")

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        try:
            self.close()
        except AudioError:
            if exc_type is None:
                raise
