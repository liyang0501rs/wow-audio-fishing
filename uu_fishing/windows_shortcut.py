"""Foreground-only toggle for the native Win32 button message loop."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import sys

from .windows_input import _MODIFIERS, _SCANS, _bind


class _Key(c.Structure):
    _fields_ = [("vk", w.DWORD), ("scan", w.DWORD), ("flags", w.DWORD)]


class _Mouse(c.Structure):
    _fields_ = [("point", w.POINT), ("data", w.DWORD), ("flags", w.DWORD)]


class WindowsShortcut:
    def __init__(self, controller, user, instance):
        self.controller = controller
        self.instance = instance
        self.pid = self.hook = None
        proc = c.WINFUNCTYPE(c.c_ssize_t, c.c_int, w.WPARAM, w.LPARAM)
        self.callback = proc(self._event)
        self.install = _bind(user, "SetWindowsHookExW", w.HANDLE, c.c_int, proc, w.HINSTANCE, w.DWORD)
        self.remove = _bind(user, "UnhookWindowsHookEx", w.BOOL, w.HANDLE)
        self.forward = _bind(user, "CallNextHookEx", c.c_ssize_t, w.HANDLE, c.c_int, w.WPARAM, w.LPARAM)
        self.key_state = _bind(user, "GetAsyncKeyState", c.c_short, c.c_int)

    def update(self):
        pid = self.controller.shortcut_pid(None)
        if self.pid == pid:
            return
        self.close()
        if pid is not None:
            self.pid = pid
            kind = 13 if self.controller.shortcut in _SCANS else 14  # WH_KEYBOARD_LL / WH_MOUSE_LL
            self.hook = self.install(kind, self.callback, self.instance, 0)
            if not self.hook:
                print(f"启停快捷键不可用，请用浮窗：{c.WinError(c.get_last_error())}", file=sys.stderr)

    def _event(self, code, message, lp):
        if code == 0 and self.pid is not None and self._match(message, lp):
            return 1
        return self.forward(None, code, message, lp)

    def _match(self, message, lp):
        key = self.controller.shortcut
        if key in _SCANS:
            event = _Key.from_address(lp)
            scan = event.scan | (0xe000 if event.flags & 1 else 0)
            if event.flags & 0x10 or scan != _SCANS[key]:  # Ignore injected input.
                return False
            down = not (event.flags & 0x80)
            if down and not self.controller._shortcut_held and self.key_state(event.vk) & 0x8000:
                return False  # Press began before focus changed or as part of a chord.
        else:
            if message not in (0x0207, 0x0208, 0x020A, 0x020B, 0x020C):
                return False
            event = _Mouse.from_address(lp)
            if event.flags & 1:
                return False
            if message == 0x020A:
                delta = c.c_short(event.data >> 16).value
                if not delta or key != ("wheel_up" if delta > 0 else "wheel_down"):
                    return False
                down = True
            else:
                button = 3 if message in (0x0207, 0x0208) else 3 + (event.data >> 16)
                if key != f"mouse{button}":
                    return False
                down = message in (0x0207, 0x020B)
        return self.controller.shortcut_event(
            self.pid, down=down, modified=any(self.key_state(k) & 0x8000 for k in _MODIFIERS))

    def close(self):
        if self.hook:
            self.remove(self.hook)
        self.pid = self.hook = None
        self.controller.shortcut_reset()
