"""Command line entry points. Listening and offline commands never send a key."""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime
import json
import math
import os
from pathlib import Path
import platform
import re
import sys
import threading
import time
from typing import Any
from unicodedata import east_asian_width

import numpy as np

from . import __version__
from .config import AppConfig, ConfigError, PROJECT_ROOT, load_config, validate_config
from .monitor import NearMissMonitor
from .session_log import SessionLog


_TARGET_GRACE_SECONDS = 3.0


def _cfg(args: argparse.Namespace) -> AppConfig:
    cfg = load_config(args.config)
    if getattr(args, "action_key", None) is not None:
        cfg = replace(cfg, input=replace(cfg.input, action_key=args.action_key))
    if getattr(args, "threshold", None) is not None:
        cfg = replace(cfg, detector=replace(cfg.detector, threshold=args.threshold))
    limits = cfg.limits
    if getattr(args, "minutes", None) is not None:
        limits = replace(limits, duration_minutes=args.minutes)
    if getattr(args, "max_reels", None) is not None:
        limits = replace(limits, max_reels=args.max_reels)
    return validate_config(replace(cfg, limits=limits))


def _detector(cfg: AppConfig):
    from .templates import make_detector
    return make_detector(template_dir=cfg.templates_path,
                         use_builtin=cfg.detector.use_builtin,
                         threshold=cfg.detector.threshold,
                         onset_seconds=cfg.detector.onset_seconds,
                         refractory_seconds=cfg.detector.refractory_seconds)


def _desktop_backend():
    if sys.platform == "darwin":
        from . import macos
        return macos
    if sys.platform == "win32":
        from . import windows_input
        return windows_input
    raise RuntimeError("窗口控制仅支持 macOS 和 Windows")


def _source(cfg: AppConfig, *, target=None, cancel=None):
    from .audio import LiveAudioSource
    mac_app = None
    if sys.platform == "darwin":
        from .macos_audio import choose_capture_app
        mac_app = choose_capture_app(cfg.audio.macos_app, target.pid if target is not None else None)
    return LiveAudioSource(sample_rate=22050, block_seconds=cfg.audio.block_seconds,
                           read_timeout=cfg.audio.read_timeout,
                           queue_seconds=cfg.audio.queue_seconds, windows_device=cfg.audio.windows_device,
                           mac_app=mac_app, cancel=cancel if mac_app is not None else None)


def _finite(value: float, name: str, lo: float, hi: float) -> float:
    if not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(f"{name} 必须在 {lo:g}～{hi:g} 之间")
    return value


def _choose_window(args: argparse.Namespace, cfg: AppConfig):
    windows = _desktop_backend().list_windows()
    if getattr(args, "window_id", None) is not None:
        found = [window for window in windows if window.window_id == args.window_id]
    else:
        app_filter = cfg.target.app_contains.casefold()
        title_filter = cfg.target.title_contains.casefold()
        found = [window for window in windows
                 if app_filter in window.app_name.casefold() and title_filter in window.title.casefold()]
    if not found:
        raise RuntimeError("找不到目标窗口；请用 windows 查找窗口编号")
    if len(found) != 1:
        text = "; ".join(f"{w.window_id}: {w.app_name} / {w.title}" for w in found)
        raise RuntimeError("目标不唯一，请用 --window-id 指定窗口：" + text)
    return found[0]


def _focused_target(cfg: AppConfig):
    desktop = _desktop_backend()
    target = desktop.focused_window_info()
    if target is None:
        hint = "请先切到目标远程窗口再启动。"
        if sys.platform == "darwin":
            trusted, detail = desktop.accessibility_status()
            if not trusted:
                hint = detail
        raise RuntimeError(f"无法证实当前前台窗口的 ID 和 PID；未发键。{hint}")
    if (cfg.target.app_contains.casefold() not in target.app_name.casefold()
            or cfg.target.title_contains.casefold() not in target.title.casefold()):
        raise RuntimeError("前台窗口不符合应用或标题筛选；未启动")
    return target


def _gui_target(cfg: AppConfig):
    desktop = _desktop_backend()
    if sys.platform == "darwin":
        app = desktop.frontmost_app_info()
        if (app is None or cfg.target.app_contains.casefold() not in app.app_name.casefold()
                or not desktop.game_app_is_running(app, cfg.audio.macos_app)):
            raise RuntimeError("请切到本机 WoW 或符合配置的远程客户端")
        if cfg.target.title_contains and _focused_target(cfg).pid != app.pid:
            raise RuntimeError("前台窗口与选中的游戏进程不一致")
        return app

    window = _focused_target(cfg)
    known = {"wow.exe", "wowclassic.exe", "gameviewer.exe", "uuremote.exe", "mstsc.exe", "msrdc.exe"}
    if (window.pid == os.getpid() or (window.app_name.casefold() not in known
                                    and not (cfg.target.app_contains.strip() or cfg.target.title_contains.strip()))):
        raise RuntimeError("请切到 WoW 或远程游戏窗口；其他客户端请设置目标筛选")
    return window


def _countdown(seconds: float, stopped=lambda: False, *, consume=None, show=None) -> bool:
    end = time.monotonic() + seconds
    announced = None
    while (left := math.ceil(end - time.monotonic())) > 0:
        if stopped():
            return False
        if left != announced:
            print(f"{left} 秒：请切到目标窗口", flush=True)
            if show is not None:
                show(f"{left} 秒")
            announced = left
        if consume is not None:
            consume()  # A live source is already open: drain it, never queue countdown audio.
        else:
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))
    return not stopped()


def _monitor_line(text: str) -> None:
    print(_monitor_text(text), flush=True)


def _monitor_text(text: str) -> str:
    return f"[{datetime.now():%H:%M:%S}] {text}"


class _RunOutput:
    """Keep transient action hints out of terminal history and redirected output."""

    def __init__(self) -> None:
        self._width = 0

    def line(self, text: str, *, transient: bool = False) -> None:
        if transient:
            if not sys.stdout.isatty():
                return
            message = _monitor_text(text)
            width = sum(2 if east_asian_width(ch) in ("W", "F") else 1 for ch in message)
            print(message + " " * max(0, self._width - width), end="\r", flush=True)
            self._width = width
        else:
            self.clear()
            _monitor_line(text)

    def clear(self) -> None:
        if self._width:
            print(" " * self._width, end="\r", flush=True)
            self._width = 0


def cmd_config(args: argparse.Namespace) -> int:
    print(json.dumps(_cfg(args).to_dict(), indent=2, ensure_ascii=False))
    return 0


def cmd_devices(args: argparse.Namespace) -> int:
    if sys.platform == "darwin":
        from .macos_audio import list_capture_apps
        apps = list_capture_apps()
        for app in apps:
            print(f"{app.name} | PID={app.pid} | macos_app={app.kind}")
        if not apps:
            print("没有可直采的应用；请先打开本机 WoW 或远程客户端。")
        return 0
    if sys.platform != "win32":
        raise RuntimeError("实时采音仅支持 macOS 或 Windows；可用 WAV 离线识别")
    from .wasapi import list_loopbacks
    devices = list_loopbacks()
    if not devices:
        raise RuntimeError("没有可用的 WASAPI 输出回环；请检查本机的声音输出设备")
    for device in devices:
        print(f"{device.name} | id={device.id} | 输入通道={device.channels}")
    print('audio.windows_device 默认为 "default"；可指定唯一回环名称或以上编号，不使用麦克风。')
    return 0


def cmd_windows(args: argparse.Namespace) -> int:
    desktop = _desktop_backend()
    focus = desktop.focused_window_info()
    windows = desktop.list_windows()
    identity = (focus.window_id, focus.pid) if focus else None
    marked = False
    for window in windows:
        is_current = (window.window_id, window.pid) == identity
        marked |= is_current
        flag = "*" if is_current else " "
        print(f"{flag} id={window.window_id:<8} pid={window.pid:<7} {window.app_name} | {window.title}")
    if marked:
        print("* = 本次核验的前台窗口")
    elif sys.platform == "darwin":
        trusted, detail = desktop.accessibility_status()
        print(f"[WARN] 未核验到前台窗口。{'AX 检查已通过，但找不到一致的窗口身份。' if trusted else detail}")
    else:
        print("[WARN] 未核验到可用的前台窗口。")
    print("只列窗口，不发键。")
    if not windows:
        print("未能列出窗口：请检查窗口是否可见以及系统隐私权限。")
        return 2
    return 0


def cmd_templates(args: argparse.Namespace) -> int:
    from .templates import list_templates
    from .wav_io import read_wav
    cfg = _cfg(args)
    paths = list_templates(template_dir=cfg.templates_path, use_builtin=cfg.detector.use_builtin)
    for path in paths:
        samples, rate = read_wav(path)
        print(f"{path.name}: {len(samples) / rate:.2f}s @ {rate}Hz | {path}")
    detector = _detector(cfg)
    print(f"模板 {len(detector.fingerprints)} 个；基础阈值={cfg.detector.threshold:.3f}；"
          f"使用开头 {cfg.detector.onset_seconds:.2f}s；分数不是概率。")
    for fp in detector.fingerprints:
        threshold = detector.threshold_for(fp.name)
        if threshold > detector.threshold:
            print(f"{fp.name} 生效阈值={threshold:.3f}（模板最低分保护）")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    ok = True
    print(f"UU Audio Fishing {__version__} | Python {platform.python_version()} | "
          f"{platform.system()} {platform.release()} / {platform.machine()}")
    print(f"项目: {PROJECT_ROOT}\n配置基准: {cfg.base_dir}\n目标: 启动时锁定的前台窗口")
    try:
        detector = _detector(cfg)
        print(f"[OK] 模板已加载: {len(detector.fingerprints)}")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[FAIL] 模板: {exc}")
        ok = False
    if sys.platform not in ("darwin", "win32"):
        print("[INFO] 当前平台只支持离线 WAV 识别、配置和单元测试。")
        return 2
    if sys.platform == "darwin":
        ok = _diagnose_macos(cfg, args.request_permissions) and ok
    else:
        print("[INFO] Windows 使用 WASAPI 输出回环，只检查采音，不请求发键权限。")
    if not args.no_audio:
        ok = _probe_audio(cfg, args.probe_seconds) and ok
    print("不会发键。仅在采集整个输出设备时，其他应用声音可能混入。")
    print("doctor 只检查，不启动运行，也不会驻留。")
    if ok and sys.platform == "darwin":
        print("要启动真实循环，在同一 Mac 终端运行：.venv/bin/python wow_fishing.py run --enable-input --minutes 3 --max-reels 3")
    return 0 if ok else 2


def _diagnose_macos(cfg: AppConfig, request_permissions: bool) -> bool:
    ok = True
    if platform.machine() != "arm64":
        print("[WARN] 当前 Python 不是原生 arm64；M4 建议使用原生 Python 3.12，避免 Rosetta 混装依赖。")
    from .macos import accessibility_status, input_monitoring_status, keyboard_post_status, list_windows
    if request_permissions:
        print("[INFO] 正在向系统请求权限；不保证弹窗或立即生效。设置后请重开终端，运行 doctor --no-audio 复查。")
    for name, check, required in (("前台窗口控制（AX）", accessibility_status, True),
                                  ("Quartz 发键权限", keyboard_post_status, True),
                                  ("快捷键输入监控", input_monitoring_status, False)):
        missing = "FAIL" if required else "INFO"
        try:
            permitted, detail = check(request=request_permissions and required)
            print(f"[{'OK' if permitted else missing}] {name}: {detail}")
            ok = ok and (permitted or not required)
        except (OSError, RuntimeError) as exc:
            print(f"[{missing}] {name}: {exc}")
            ok = ok and not required
    try:
        choices = [w for w in list_windows() if cfg.target.app_contains.casefold() in w.app_name.casefold()]
        print(f"[{'OK' if choices else 'WARN'}] 符合应用筛选的窗口: {len(choices)}；详见 windows 命令")
    except (OSError, RuntimeError) as exc:
        print(f"[WARN] 窗口枚举: {exc}")
    return ok


def _probe_audio(cfg: AppConfig, seconds: float) -> bool:
    try:
        with _source(cfg) as source:
            peak = -120.0
            start = time.monotonic()
            while time.monotonic() - start < seconds:
                chunk = source.read()
                rms = float(np.sqrt(np.mean(np.asarray(chunk.samples, dtype=np.float64) ** 2)))
                peak = max(peak, 20 * math.log10(rms + 1e-12))
            print(f"[OK] 音频输入: {source.name}；探测最大块电平 {peak:.1f} dBFS")
            if peak < -75:
                if source.mac_app is not None:
                    print("[WARN] 目标应用音频近静音；请让游戏实际出声，并确认 UU Fishing Audio 已获系统音频录制权限。")
                else:
                    print("[WARN] 输入近静音。请播放游戏声音，检查是否输出到选定设备。静音不等于断流。")
            elif peak < -35:
                print("[WARN] 本次短时探测电平较低；可能只是未播放咬钩声。"
                      "这不是识别失败阈值，请在实际咬钩时录音验证，不要仅据此调整音量或检测阈值。")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[FAIL] 音频: {exc}")
        return False
    return True


def cmd_record(args: argparse.Namespace) -> int:
    from .wav_io import write_wav
    cfg = _cfg(args)
    seconds = _finite(args.seconds, "录音秒数", 0.5, 600)
    output = args.out.expanduser().resolve()
    if output.exists() and not args.force:
        raise FileExistsError(f"文件已存在，未覆盖: {output}（显式 --force 才可覆盖）")
    delay = cfg.input.start_delay_seconds if args.delay is None else _finite(args.delay, "倒计时", 0, 30)
    print("仅录制选定的音频源，不发送任何按键。请手动抛竿，录下咬钩声。")
    _countdown(delay)
    # Fail before recording if the destination directory cannot be created.
    output.parent.mkdir(parents=True, exist_ok=True)
    blocks, total = [], 0
    count = math.ceil(seconds * 22050)
    try:
        with _source(cfg) as source:
            print(f"录音: {source.name}")
            while total < count:
                block = source.read().samples
                block = block[:count - total]
                blocks.append(block)
                total += len(block)
    except KeyboardInterrupt:
        print("已中止；有数据时保存已录制的部分。")
    if not blocks:
        print("没有音频数据，未写文件。")
        return 130
    write_wav(output, np.concatenate(blocks), 22050, overwrite=args.force)
    print(f"已保存 {total / 22050:.2f}s PCM WAV: {output}")
    return 0


def cmd_template_add(args: argparse.Namespace) -> int:
    from .detection.features import DEFAULT_MEL
    from .detection.fingerprint import build_fingerprint
    from .wav_io import read_wav, resample, write_wav
    cfg = _cfg(args)
    if not cfg.templates_path:
        raise ConfigError("请先在配置中设置 detector.templates_dir")
    if not re.fullmatch(r"[\w-]{1,80}", args.name, flags=re.UNICODE):
        raise ValueError("模板名称限 1～80 个文字/数字/下划线/连字符，不可含路径或扩展名")
    start = _finite(args.start, "片段开始时间", 0, 86400)
    duration = _finite(args.duration, "片段长度", cfg.detector.onset_seconds, 30)
    samples, rate = read_wav(args.file)
    begin, end = round(start * rate), round((start + duration) * rate)
    if begin >= len(samples) or end > len(samples):
        raise ValueError(f"裁剪范围超出录音 {len(samples) / rate:.3f}s；不会自动补静音")
    excerpt = resample(samples[begin:end], rate, 22050)
    # Validate before writing; a bad/silent selection must not pollute the template directory.
    onset = excerpt[:int(cfg.detector.onset_seconds * 22050)]
    if float(np.std(onset)) < 1e-5:
        raise ValueError("所选片段的分析开头近静音，不能作为咬钩模板；请重新对齐开始位置")
    fingerprint = build_fingerprint(args.name, excerpt, DEFAULT_MEL, onset_s=cfg.detector.onset_seconds)
    if float(np.linalg.norm(fingerprint.feats)) < 0.5:
        raise ValueError("所选片段开头没有可用的声谱变化，未写入模板")
    cfg.templates_path.mkdir(parents=True, exist_ok=True)
    output = cfg.templates_path / (args.name + ".wav")
    write_wav(output, excerpt, 22050, overwrite=args.force)
    print(f"已添加: {output}\n请使用另一份 UU 录音执行 listen --file 验证，不能只用模板自身证明效果。")
    return 0


def cmd_listen(args: argparse.Namespace) -> int:
    from .wav_io import iter_wav_chunks
    cfg = _cfg(args)
    seconds = _finite(args.seconds, "监听秒数", 0, 86400)
    detector = _detector(cfg)
    log = SessionLog(PROJECT_ROOT / "logs")
    count = 0
    processed = 0.0
    near_miss = NearMissMonitor()
    _monitor_line("仅监听，不发键")
    log.write("listen_start", version=__version__, config=cfg.to_dict(),
              file=str(args.file) if args.file else None)

    def report_miss(peak) -> None:
        if peak is not None:
            log.write("near_miss", clip=peak.clip, score=peak.score, threshold=peak.threshold,
                      processed_seconds=processed)
            _monitor_line(f"未达标 {peak.score:.2f}")

    def process(chunk) -> bool:
        nonlocal count, processed
        processed += len(chunk.samples) / chunk.sample_rate
        events = detector.feed(chunk)
        if events:
            near_miss.discard()
            detector.take_peaks()
        else:
            report_miss(near_miss.observe(processed if args.file else time.monotonic(), detector))
        for event in events:
            count += 1
            log.write("bite", clip=event.clip, score=float(event.score), onset=float(event.t),
                      processed_seconds=processed)
            _monitor_line(f"咬钩 {event.score:.2f}")
        return seconds <= 0 or processed < seconds

    try:
        if args.file:
            for chunk in iter_wav_chunks(args.file, sample_rate=22050, block_seconds=cfg.audio.block_seconds):
                if not process(chunk):
                    break
        else:
            with _source(cfg) as source:
                _monitor_line(f"音频输入：{source.name}")
                while process(source.read()):
                    pass
    except KeyboardInterrupt:
        pass
    finally:
        report_miss(near_miss.finish(processed if args.file else time.monotonic()))
        _monitor_line(f"结束｜咬钩 {count} 次")
        log.write("listen_summary", events=count, processed_seconds=processed)
    return 0


def cmd_test_key(args: argparse.Namespace) -> int:
    desktop = _desktop_backend()
    mac = sys.platform == "darwin"
    if args.system_event and not mac:
        raise ValueError("--system-event 是 macOS 专用测试选项；Windows 使用经前台校验的 SendInput")
    cfg = _cfg(args)
    target = _choose_window(args, cfg) if args.window_id is not None else None
    expected_app = args.frontmost_app.strip() if args.frontmost_app is not None else None
    if expected_app == "" or (args.system_event and not expected_app):
        raise ValueError("系统事件测试必须用 --frontmost-app 指定预期的前台应用名称")
    mode = ("系统事件" if args.system_event else "定向发键") if mac else "前台发键"
    if not args.send:
        label = expected_app or (target.label if target else "启动时核验的前台窗口")
        print(f"预览：{mode}｜{label}｜{cfg.input.action_key!r}。未发送；加 --send 才执行。")
        return 0
    default_delay = cfg.input.start_delay_seconds if mac else (cfg.input.start_delay_seconds or 3.0)
    delay = default_delay if args.delay is None else _finite(args.delay, "倒计时", 0, 30)
    print("仅测试一次完整按下/松开；不会启动钓鱼循环。请松开所有修饰键。")
    _countdown(delay)
    if expected_app:
        target = desktop.frontmost_app_info() if mac else desktop.focused_window_info()
        if target is None or target.app_name.casefold() != expected_app.casefold():
            actual = target.app_name if target else "无法确认"
            raise RuntimeError(f"预期前台为 {expected_app}，实际为 {actual}；未发键")
    elif target is None:
        target = _focused_target(cfg)
    print(f"{mode}｜目标：{target.app_name}")
    keyboard_type = desktop.MacKeyboard if mac else desktop.WindowsKeyboard
    keyboard = keyboard_type(target, key=cfg.input.action_key, hold_seconds=cfg.input.hold_seconds)
    if args.system_event:
        keyboard.press(targeted=False, allow_app_system_event=True)
    else:
        keyboard.press(targeted=True)
    print("已向系统提交一次按键；请观察远端是否响应。")
    return 0


def cmd_test_background_key(args: argparse.Namespace) -> int:
    if sys.platform != "darwin":
        raise ValueError("本次后台单键测试仅支持 macOS，本机 WoW")
    if args.send and os.environ.get("SSH_CONNECTION"):
        raise RuntimeError("请在 Mac 图形桌面的终端亲自运行；SSH 不发送游戏按键")
    from .macos import MacKeyboard, local_wow_target

    cfg = _cfg(args)
    target = local_wow_target()
    keyboard = MacKeyboard(target, key=cfg.input.action_key, hold_seconds=cfg.input.hold_seconds)
    print(f"后台单键测试｜{target.app_name}（PID {target.pid}）｜{keyboard.key!r}", flush=True)
    if not args.send:
        print("仅预览；加 --send 才向这一个 WoW 进程提交一次按键。")
        return 0
    delay = _finite(args.delay, "倒计时", 0, 30)
    print("请切到另一个应用并松开修饰键。仅发送一次，不启动钓鱼循环。", flush=True)
    _countdown(delay)
    submitted = False

    def record_submission():
        nonlocal submitted
        submitted = True

    try:
        keyboard.press(targeted=True, background="only", on_submitted=record_submission)
    except RuntimeError:
        if submitted:
            print("按下事件已提交，但测试中断；请先看 WoW 是否已抛竿，勿直接重试。", flush=True)
        raise
    print("已向后台 WoW 提交一次按下／松开；请观察游戏是否抛竿，前台应用是否收到字符。")
    return 0


class _GuiAudio:
    """One detector and playback stream per floating button, one active session at a time."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.detector = None
        self.source = None
        self.target = None
        self._lock = threading.Lock()
        self._prepared = False

    def prepare(self, target):
        # The foreground probe runs on the UI thread; never wait for a device there.
        if self._prepared or self.source is not None or not self._lock.acquire(blocking=False):
            return
        try:
            if self.detector is None:
                self.detector = _detector(self.cfg)
            if sys.platform != "darwin" or target is not None:
                self._prepared = True
                self._open(self.cfg, target)
        except (OSError, RuntimeError, ValueError):
            # Retry on explicit start; a failed preflight must not disable the shortcut.
            self._prepared = True
        finally:
            self._lock.release()

    def _open(self, cfg, target):
        source = _source(cfg, target=target)
        source.prepare()
        self.source, self.target = source, target

    def acquire(self, cfg, target):
        with self._lock:
            if (self.detector is None or self.cfg.detector != cfg.detector
                    or self.cfg.templates_path != cfg.templates_path):
                self.detector = _detector(cfg)
            if self.source is not None and (self.source.failed or self.cfg.audio != cfg.audio
                                            or (sys.platform == "darwin" and target != self.target)):
                self.close()
            self.cfg = cfg
            if self.source is None:
                self._open(cfg, target)
            return self.detector, self.source

    def close(self):
        source, self.source = self.source, None
        if source is not None:
            source.close()


def cmd_run(args: argparse.Namespace, *, controls=None, show_button=None, select_gui_target=None,
            gui_audio=None) -> int:
    from .audio import AudioCancelled
    from .engine import ActionBlocked, Controls, FishingEngine, FocusLost, InputDeferred
    desktop = _desktop_backend()
    mac = sys.platform == "darwin"
    background = False
    keyboard_type = desktop.MacKeyboard if mac else desktop.WindowsKeyboard
    if not mac and args.hotkeys:
        raise ValueError("Windows 不支持 F8/F9 全局热键；用浮窗按钮或 Ctrl+C 停止")
    cfg = _cfg(args)
    select_at_deadline = args.window_id is None
    target = None if select_at_deadline else _choose_window(args, cfg)
    real_input = bool(args.enable_input)
    auto_start = select_at_deadline or args.auto_start or not args.hotkeys
    if controls is None:
        controls = Controls(paused=real_input and not auto_start)
    keyboard = None  # Without --enable-input no keyboard backend is used.
    log_dir = getattr(args, "log_dir", None) or PROJECT_ROOT / "logs"
    log = SessionLog(log_dir)
    path = log.path
    hotkeys = None
    output = _RunOutput()
    if args.hotkeys:
        output.line("F8 启停｜F9 退出")

    bite_score: float | None = None

    def emit(event: str, data: dict[str, Any]) -> None:
        nonlocal bite_score
        log.write(event, **data)
        if event == "action":
            label = "抛竿" if data["action"] == "cast" else "收杆"
            output.line(label if real_input else "模拟" + label, transient=True)
        elif event == "bite":
            output.line(f"咬钩 {data['score']:.2f}")
        elif event == "near_miss":
            output.line(f"未达标 {data['score']:.2f}")
        elif event == "timeout":
            output.line("超时")
        elif event == "state" and data["state"] == "paused":
            output.line(f"暂停：{data.get('reason', '已暂停')}")
        elif event == "focus":
            focused = data["focused"]
            listening = focused and data["state"] in ("settle", "listen", "reel_wait")
            if background:
                output.line("已重新核验原目标，继续" if focused else "等待重新核验原目标")
            else:
                output.line("原目标已回到前台，继续" if focused else "等待切回原目标；计时继续")
            if not focused:
                bite_score = None
            if show_button is not None:
                show_button("green" if listening else "orange")
            elif hud is not None:
                text = "等待上钩" if listening else "等待抛竿"
                hud.show(text if focused else "等待切回目标")
            return
        elif event == "summary":
            output.clear()
            print(f"结束 {data['reel_actions']}", flush=True)
        # An action event follows a completed (or simulated) tap. A bite is not a reel.
        if show_button is not None:
            if event == "action":
                if data["action"] == "cast":
                    bite_score = None
                    show_button("green")
                else:
                    show_button("orange", score=bite_score, reeled=real_input)
            elif event == "bite":
                bite_score = data["score"]
            elif event == "state" and data["state"] == "paused":
                controls.stop(data.get("reason", "暂停"))
            elif event == "state" and data["state"] in ("resync", "retry_wait"):
                show_button("orange")
            return
        if hud is None:
            return
        if event == "action":
            if data["action"] == "cast":
                hud.show("等待上钩")
            elif data["action"] == "reel":
                hud.show("等待抛竿")
        elif event == "state":
            if data["state"] == "paused":
                hud.show("已暂停")
            elif data["state"] in ("ready", "resync", "retry_wait"):
                hud.show("等待抛竿")

    def action() -> None:
        if controls.stop_event.is_set() or controls.snapshot()[0]:
            raise ActionBlocked("已暂停/停止")
        if keyboard is not None:
            submitted = False

            def record_submission():
                nonlocal submitted
                submitted = True

            try:
                options = {"background": "allow"} if background else {}
                keyboard.press(targeted=True, cancelled=controls.stop_event.is_set,
                               on_submitted=record_submission, **options)
            except desktop.TargetUnfocused as exc:
                raise FocusLost(str(exc), submitted=submitted) from exc
            except desktop.KeyBusy as exc:
                if show_button is not None:
                    show_button("orange")
                raise InputDeferred(str(exc), submitted=submitted) from exc
            except desktop.FocusError as exc:
                raise ActionBlocked(str(exc)) from exc

    failed_since: float | None = None

    def record_target_check(stage: str, issue: str | None) -> None:
        nonlocal failed_since
        if issue is None and failed_since is None:
            return
        now = time.monotonic()
        if failed_since is None:
            failed_since = now
        elapsed = now - failed_since
        if issue is None:
            failed_since = None
            log.write("target_recovered", stage=stage, pid=target.pid, elapsed_seconds=elapsed)
            return
        if elapsed >= _TARGET_GRACE_SECONDS and not controls.stop_event.is_set():
            controls.stop(f"连续 {_TARGET_GRACE_SECONDS:g} 秒无法核验原目标：{issue}")
        log.write("target_check_failed", stage=stage, pid=target.pid, detail=issue,
                  elapsed_seconds=elapsed)

    def target_ready() -> bool:
        if show_button is not None and mac:
            issue = desktop.game_app_issue(target)
            record_target_check("loop", issue)
            if issue is not None:
                return False
        elif show_button is not None and not desktop.window_is_running(target):
            controls.stop("原游戏或远程客户端已关闭；请重开工具")
            return False
        return background or desktop.is_focused(target)

    phase = "F8/F9 热键"
    try:
        log.write("startup", version=__version__, real_input=real_input, auto_start=auto_start,
                  hotkeys=args.hotkeys, targeted=mac and real_input)
        # If explicitly requested, start the listener before opening audio.
        if args.hotkeys:
            from .hotkeys import GlobalHotkeys
            hotkeys = GlobalHotkeys(controls.toggle, lambda: controls.stop("F9 停止"))
            hotkeys.start()
        if controls.stop_event.is_set():
            return 0
        phase = "状态条"
        from contextlib import ExitStack
        with ExitStack() as stack:
            hud = None
            if mac and show_button is None:
                from .overlay import StatusOverlay
                hud = stack.enter_context(StatusOverlay())
            if show_button is not None and select_at_deadline:
                phase = "锁定目标"
                try:
                    select = _gui_target if select_gui_target is None else select_gui_target
                    target = select(cfg)
                    if mac:
                        issue = desktop.game_app_issue(target)
                        if issue is not None:
                            raise RuntimeError(f"无法核验原目标：{issue}")
                    elif not desktop.window_is_running(target):
                        raise RuntimeError("原游戏或远程客户端已关闭；请重开工具")
                except (OSError, RuntimeError, ValueError) as exc:
                    log.write("target_unavailable", detail=str(exc))
                    raise
                background = mac and real_input and not os.environ.get("SSH_CONNECTION")
            delay = 0.0
            if auto_start and show_button is None:
                delay = cfg.input.start_delay_seconds
                if not mac and real_input and not delay:
                    delay = 3.0
                if getattr(args, "delay", None) is not None:
                    delay = _finite(args.delay, "倒计时", 0, 30)
            # macOS captures the same process it controls, so resolve it after the countdown.
            mac_select = mac and show_button is None and select_at_deadline
            if mac_select:
                phase = "启动倒计时"
                if not _countdown(delay, controls.stop_event.is_set, show=hud.show if hud is not None else None):
                    return 0
                phase = "锁定前台窗口"
                target = _focused_target(cfg)
            phase = "加载音效模板"
            if gui_audio is not None:
                detector, stream = gui_audio.acquire(cfg, target)
                phase = "实时音频"
                source = stack.enter_context(stream.session(controls.stop_event))
            else:
                detector = _detector(cfg)
                phase = "实时音频"
                source = stack.enter_context(_source(cfg, target=target, cancel=controls.stop_event))
                source.read()  # A quiet game still supplies frames; a broken stream does not.
            if auto_start and not mac_select:
                phase = "启动倒计时"
                if not _countdown(delay, controls.stop_event.is_set, consume=source.read,
                                  show=hud.show if hud is not None else None):
                    return 0
            phase = "锁定前台窗口"
            if target is None:
                target = _focused_target(cfg)
            if controls.stop_event.is_set():
                return 0
            source.flush()  # Never pass preflight/countdown audio to the detector.
            if real_input:
                options = {"on_target_check": record_target_check} if background else {}
                keyboard = keyboard_type(target, key=cfg.input.action_key,
                                         hold_seconds=cfg.input.hold_seconds, **options)
            print(target.app_name, flush=True)
            if real_input and not auto_start:
                output.line("切回目标窗口，按 F8 开始")
            log.write("run_start", version=__version__, real_input=real_input,
                      target=vars(target), target_scope="app" if mac and isinstance(target, desktop.AppInfo) else "window",
                      audio_source=source.name, background=background, config=cfg.to_dict())
            def preview_score(score: float) -> None:
                show_button(score=score)

            engine = FishingEngine(cfg, source, detector, action, target_ready,
                                    controls, emit=emit,
                                    verify_audio_before_retry=real_input and source.mac_app is not None,
                                    preview_score=preview_score if show_button is not None else None)
            phase = "钓鱼循环"
            engine.run(audio_ready=gui_audio is not None)
            phase = "关闭音频和状态条"
    except AudioCancelled:
        if not controls.stop_event.is_set():
            raise
    except (OSError, RuntimeError, ValueError) as exc:
        log.write("run_error", phase=phase, detail=str(exc))
        raise RuntimeError(f"{phase}：{exc}（日志：{path}）") from exc
    finally:
        reason = controls.stop_reason
        controls.stop("会话已结束")
        try:
            output.clear()
        finally:
            try:
                if hotkeys is not None:
                    hotkeys.stop()
            finally:
                log.write("run_exit", phase=phase, reason=reason)
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    if sys.platform == "win32":
        from .windows_ui import run_button_ui
    elif sys.platform == "darwin":
        from .button_ui import run_button_ui
    else:
        raise RuntimeError("浮窗仅支持 macOS 和 Windows")

    cfg = _cfg(args)
    try:
        locked_target = _gui_target(cfg)
    except (OSError, RuntimeError):
        # Launching from a terminal commonly means no game is frontmost yet.
        locked_target = None

    audio = _GuiAudio(cfg)
    audio.prepare(locked_target)

    def select_target(cfg):
        nonlocal locked_target
        if locked_target is None:
            locked_target = _gui_target(cfg)
        return locked_target

    def shortcut_pid(pressed_pid):
        """Probe without locking; commit the selection only on a matching press."""
        nonlocal locked_target
        try:
            target = locked_target or _gui_target(cfg)
            if not _desktop_backend().is_focused(target):
                return None
            if pressed_pid is None:
                audio.prepare(target)
            if pressed_pid is not None:
                if target.pid != pressed_pid:
                    return None
                locked_target = target
            return target.pid
        except (OSError, RuntimeError, ValueError):
            return None

    def run_session(controls, show, action_key):
        # Only an explicit start may send input.
        run_args = argparse.Namespace(config=args.config, window_id=None, action_key=action_key,
                                      log_dir=getattr(args, "log_dir", None),
                                      enable_input=True, targeted=True, auto_start=True,
                                      hotkeys=False, minutes=0.0, max_reels=getattr(args, "max_reels", 0))
        cmd_run(run_args, controls=controls, show_button=show, select_gui_target=select_target,
                gui_audio=audio)

    try:
        run_button_ui(run_session, shortcut_pid)
    finally:
        audio.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="macOS / Windows 本机或远程纯音频钓鱼")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, default=None, help="TOML；相对路径以该文件目录为基准")
    subs = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str, func):
        sub = subs.add_parser(name, help=help_text)
        sub.add_argument("--config", type=Path, default=argparse.SUPPRESS)
        sub.set_defaults(func=func)
        return sub

    command("config", "验证并显示解析后的配置（不写文件）", cmd_config)
    command("devices", "列出 Mac 采音应用或 Windows 回环设备", cmd_devices)
    command("windows", "列出窗口与明确前台标记", cmd_windows)
    command("templates", "检查内置/自定义音效模板", cmd_templates)
    doctor = command("doctor", "检查环境、模板和采音，不发键", cmd_doctor)
    doctor.add_argument("--request-permissions", action="store_true", help="请求系统显示权限提示，不自动授权")
    doctor.add_argument("--no-audio", action="store_true")
    doctor.add_argument("--probe-seconds", type=float, default=1.0)
    record = command("record", "录制选定音频为 PCM WAV，不发键", cmd_record)
    record.add_argument("--out", type=Path, required=True)
    record.add_argument("--seconds", type=float, default=15)
    record.add_argument("--delay", type=float, default=None)
    record.add_argument("--force", action="store_true")
    add = command("template-add", "裁剪实际 UU 录音为自定义模板", cmd_template_add)
    add.add_argument("file", type=Path)
    add.add_argument("--name", required=True)
    add.add_argument("--start", type=float, default=0)
    add.add_argument("--duration", type=float, default=1.2)
    add.add_argument("--force", action="store_true")
    listen = command("listen", "纯监听；--file 可以跨平台离线验证", cmd_listen)
    listen.add_argument("--file", type=Path)
    listen.add_argument("--seconds", type=float, default=0)
    listen.add_argument("--threshold", type=float)
    key = command("test-key", "预览单次按键；--send 才实际发送", cmd_test_key)
    key_target = key.add_mutually_exclusive_group()
    key_target.add_argument("--window-id", type=int)
    key_target.add_argument("--frontmost-app", help="仅当前台应用名称与指定名称一致时测试")
    key.add_argument("--send", action="store_true")
    key_mode = key.add_mutually_exclusive_group()
    key_mode.add_argument("--targeted", action="store_true", help="定向发键（默认）")
    key_mode.add_argument("--system-event", action="store_true", help="测试系统事件；必须指定 --frontmost-app")
    key.add_argument("--delay", type=float)
    background_key = command("test-background-key", "Mac 本机 WoW 后台单键测试，默认只预览", cmd_test_background_key)
    background_key.add_argument("--send", action="store_true", help="只发送一次配置中的抛竿键")
    background_key.add_argument("--delay", type=float, default=8.0, help="切换前台应用的倒计时（默认 8 秒）")
    run = command("run", "纯音频状态机；默认干跑，--enable-input 才发键", cmd_run)
    run.add_argument("--window-id", type=int, help="固定使用指定窗口；省略时锁定启动时的前台窗口")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--enable-input", action="store_true")
    mode.add_argument("--dry-run", action="store_true", help="显式指定不发送按键（默认）")
    run.add_argument("--targeted", action="store_true", help="兼容旧命令；始终核验前台目标")
    run.add_argument("--auto-start", action="store_true", help="与 --hotkeys、--window-id 一起使用时，倒计时开始而不是等 F8")
    run.add_argument("--delay", type=float, help="启动前等待秒数；GUI 不等待")
    keys = run.add_mutually_exclusive_group()
    keys.add_argument("--hotkeys", action="store_true", help="可选：启用 F8/F9（需要输入监控）")
    keys.add_argument("--no-hotkeys", dest="hotkeys", action="store_false", help="不监听全局快捷键（默认），Ctrl+C 退出")
    run.set_defaults(hotkeys=False)
    run.add_argument("--threshold", type=float)
    run.add_argument("--minutes", type=float)
    run.add_argument("--max-reels", type=int)
    gui = command("gui", "打开钓鱼浮窗并预热采音；手动启动后才发键", cmd_gui)
    gui.add_argument("--max-reels", type=int, default=0, help="本次会话的收杆上限，0 表示不限")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            _finite(args.probe_seconds, "探测秒数", 0.1, 10)
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\n已停止，未继续发送按键。", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
