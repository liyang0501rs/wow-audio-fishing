"""Capture game playback through an unmuted, private Core Audio tap."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import platform
import plistlib
import select
import socket
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

import numpy as np

from .audio import AudioCancelled, AudioError, _Capture


TAP_START_TIMEOUT = 45.0
_APP_BUNDLES = {
    "wow": "com.blizzard.worldofwarcraft",
    "uu": "com.netease.uuremote",
    "windows_app": "com.microsoft.rdc.macos",
}
_APP_NAME = "UU Fishing Audio"
_APP_INFO = plistlib.dumps({
    "CFBundleExecutable": "audio-tap",
    "CFBundleIdentifier": "org.uu-fishing.audio-tap",
    "CFBundleName": _APP_NAME,
    "CFBundleDisplayName": _APP_NAME,
    "CFBundlePackageType": "APPL",
    "CFBundleVersion": "1",
    "LSBackgroundOnly": True,
    "NSAudioCaptureUsageDescription": "UU Fishing listens to World of Warcraft audio to detect a bite.",
})
_PERMISSION_HINT = "请在「隐私与安全」允许 UU Fishing Audio 录制系统音频，再重试。"


@dataclass(frozen=True)
class CaptureApp:
    kind: str
    pid: int
    name: str


def list_capture_apps() -> list[CaptureApp]:
    version = tuple(int(part) for part in platform.mac_ver()[0].split(".")[:2])
    if version < (14, 2):
        raise AudioError("音频直采需要 macOS 14.2 或更新版本")
    from AppKit import NSRunningApplication

    return [CaptureApp(kind, int(app.processIdentifier()), str(app.localizedName() or kind))
            for kind, bundle in _APP_BUNDLES.items()
            for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle)
            if not app.isTerminated()]


def choose_capture_app(mode: str, target_pid: int | None = None) -> CaptureApp:
    apps = [app for app in list_capture_apps() if mode == "auto" or mode == app.kind]
    if target_pid is not None:
        for app in apps:
            if app.pid == target_pid:
                return app
        raise AudioError("前台应用不能作为当前采音目标；请切回本机 WoW 或远程客户端，并检查 audio.macos_app")
    if mode == "auto":
        local = [app for app in apps if app.kind == "wow"]
        if local:
            apps = local
    if len(apps) == 1:
        return apps[0]
    if not apps:
        raise AudioError("没找到可直采的应用；请先打开本机 WoW 或远程客户端，并检查 audio.macos_app")
    raise AudioError("有多个可采音的进程；请用浮窗选择前台目标，或指定 audio.macos_app 并只保留一个实例")


def _run_tool(cmd, timeout: float, stop: threading.Event, operation: str) -> None:
    deadline = time.monotonic() + timeout
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE) as proc:
        try:
            while not stop.is_set():
                try:
                    _, error = proc.communicate(timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise AudioError(f"{operation}超时")
            else:
                raise AudioCancelled("已停止采音")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        if proc.returncode:
            raise AudioError(f"{operation}失败：{error.decode(errors='replace').strip()}")


def _tap_application(stop: threading.Event) -> Path:
    source = Path(__file__).with_name("macos_audio_tap.m")
    fingerprint = hashlib.sha256(source.read_bytes() + _APP_INFO).hexdigest()[:20]
    cache = Path.home() / "Library" / "Caches" / "wow-audio-fishing" / platform.machine() / fingerprint
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    app_name = f"{_APP_NAME}.app"
    installed = cache / app_name
    binary_path = Path("Contents/MacOS/audio-tap")
    if os.access(installed / binary_path, os.X_OK):
        return installed

    with TemporaryDirectory(dir=cache) as scratch:
        app = Path(scratch) / app_name
        binary = app / binary_path
        binary.parent.mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_bytes(_APP_INFO)
        cmd = ["/usr/bin/xcrun", "clang", "-fobjc-arc", "-O2", "-mmacosx-version-min=14.2",
               "-framework", "CoreAudio", "-framework", "Foundation", str(source), "-o", str(binary)]
        _run_tool(cmd, 30, stop, "用 Xcode 命令行工具编译 Mac 采音组件")
        _run_tool(["/usr/bin/codesign", "--force", "--sign", "-", str(app)], 5, stop,
                  "签名 Mac 采音组件")
        try:
            app.rename(installed)
        except OSError:
            if not os.access(installed / binary_path, os.X_OK):
                raise
    return installed


def _tap_failed(detail: str) -> AudioError:
    if detail.startswith("no-process"):
        return AudioError("目标音频进程尚未就绪；请确认游戏已经开始播放声音后重试")
    if detail.startswith(("create-tap", "start-input")):
        return AudioError(f"无法开始音频直采（{detail}）。{_PERMISSION_HINT}")
    return AudioError(f"音频直采已中断（{detail or '采音组件未返回数据'}）")


@contextmanager
def open_app_tap(target: CaptureApp, block_seconds: float, stop: threading.Event):
    app = _tap_application(stop)
    if stop.is_set():
        raise AudioCancelled("已停止采音")
    deadline = time.monotonic() + TAP_START_TIMEOUT
    with TemporaryDirectory(prefix="uuf-") as scratch, socket.socket(socket.AF_UNIX) as listener:
        address = str(Path(scratch) / "audio")
        listener.bind(address)
        listener.listen(1)
        # Launch Services makes the app, rather than the calling terminal, the permission holder.
        _run_tool(["/usr/bin/open", "-n", "-g", "-j", "-a", str(app), "--args", address, str(target.pid)],
                  8, stop, "在 Mac 图形会话启动 UU Fishing Audio")
        while not stop.is_set():
            if time.monotonic() >= deadline:
                raise AudioError("等待 UU Fishing Audio 启动超时；请在 Mac 图形会话重试")
            if select.select([listener], [], [], 0.05)[0]:
                connection, _ = listener.accept()
                break
        else:
            raise AudioCancelled("已停止采音")

        with connection:
            def read_bytes(size: int, *, startup: bool = False) -> bytes | None:
                data = bytearray()
                while len(data) < size and not stop.is_set():
                    if startup and time.monotonic() >= deadline:
                        raise AudioError(f"等待 {target.name} 音频直采超时。{_PERMISSION_HINT}")
                    if select.select([connection], [], [], 0.05)[0]:
                        chunk = connection.recv(size - len(data))
                        if not chunk:
                            raise AudioError(f"{target.name} 采音连接已关闭；请确认目标仍在运行后重试")
                        data.extend(chunk)
                return bytes(data) if len(data) == size else None

            header = bytearray()
            while len(header) < 128:
                char = read_bytes(1, startup=True)
                if char is None:
                    raise AudioCancelled("已停止采音")
                if char == b"\n":
                    break
                header.extend(char)
            else:
                raise AudioError("直采返回了无效采音格式")
            if header.startswith(b"error "):
                raise _tap_failed(header[6:].decode(errors="replace"))
            rate_text = header[5:]
            if not header.startswith(b"rate ") or not rate_text.isdigit() or not 8000 <= int(rate_text) <= 384000:
                raise AudioError("直采返回了无效采样率")
            rate = int(rate_text)
            block_bytes = 4 * max(1, round(rate * block_seconds))

            def read():
                data = read_bytes(block_bytes)
                if data is None:
                    return None
                return np.frombuffer(data, dtype="<f4"), time.monotonic()

            yield _Capture(f"{target.name} 音频直采（Core Audio Tap，PID {target.pid}）", rate, read)
