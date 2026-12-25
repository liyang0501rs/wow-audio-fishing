"""Listen for the selected toggle only on the foreground game/client process."""
from __future__ import annotations

import os
import sys

from .macos import _KEYCODES, _MODIFIER_MASK, _MOUSE_BUTTONS, _WHEEL


class MacShortcut:
    def __init__(self, controller):
        self.controller = controller
        self.pid = self.tap = self.source = self.callback = None
        self.warned = False

    def update(self):
        pid = self.controller.shortcut_pid(None)
        if self.pid == pid:
            return
        self.close()
        if pid is None:
            return
        self.pid = pid
        try:
            self._attach(pid)
        except Exception as exc:
            self.close()
            self.pid = pid
            if not self.warned:
                print(f"启停快捷键不可用，请用浮窗：{exc}", file=sys.stderr)
                self.warned = True

    def _attach(self, pid):
        import CoreFoundation as cf
        import Quartz as q
        import objc

        key = self.controller.shortcut
        if key in _KEYCODES:
            kinds = (q.kCGEventKeyDown, q.kCGEventKeyUp)
        elif key in _MOUSE_BUTTONS:
            kinds = (q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp)
        else:
            kinds = (q.kCGEventScrollWheel,)

        @objc.callbackFor(q.CGEventTapCreateForPid)
        def callback(proxy, kind, event, context):
            if kind in (q.kCGEventTapDisabledByTimeout, q.kCGEventTapDisabledByUserInput):
                self.controller.shortcut_reset()
                if self.tap is not None:
                    q.CGEventTapEnable(self.tap, True)
                return event
            if kind not in kinds or self.pid != pid:
                return event
            field = q.CGEventGetIntegerValueField
            if field(event, q.kCGEventSourceUnixProcessID) == os.getpid():
                return event
            repeat = False
            if key in _KEYCODES:
                if field(event, q.kCGKeyboardEventKeycode) != _KEYCODES[key]:
                    return event
                repeat = bool(field(event, q.kCGKeyboardEventAutorepeat))
            elif key in _MOUSE_BUTTONS:
                if field(event, q.kCGMouseEventButtonNumber) != _MOUSE_BUTTONS[key]:
                    return event
            else:
                delta = (field(event, q.kCGScrollWheelEventPointDeltaAxis1)
                         or field(event, q.kCGScrollWheelEventDeltaAxis1))
                if field(event, q.kCGScrollWheelEventMomentumPhase) or delta * _WHEEL[key] <= 0:
                    return event
            handled = self.controller.shortcut_event(
                pid, down=kind == kinds[0], modified=bool(q.CGEventGetFlags(event) & _MODIFIER_MASK),
                repeat=repeat)
            return None if handled else event

        self.callback = callback
        mask = sum(1 << kind for kind in kinds)
        for option in (q.kCGEventTapOptionDefault, q.kCGEventTapOptionListenOnly):
            self.tap = q.CGEventTapCreateForPid(pid, q.kCGHeadInsertEventTap, option, mask, callback, None)
            if self.tap is not None:
                break
        if self.tap is None:
            raise RuntimeError("请检查启动终端的输入监控权限，重开终端后再试")
        self.source = cf.CFMachPortCreateRunLoopSource(None, self.tap, 0)
        cf.CFRunLoopAddSource(cf.CFRunLoopGetCurrent(), self.source, cf.kCFRunLoopCommonModes)
        q.CGEventTapEnable(self.tap, True)
        if option == q.kCGEventTapOptionListenOnly and not self.warned:
            print("快捷键仅可监听，游戏也会收到该操作", file=sys.stderr)
            self.warned = True

    def close(self):
        if self.tap is not None:
            import CoreFoundation as cf
            if self.source is not None:
                cf.CFRunLoopRemoveSource(cf.CFRunLoopGetCurrent(), self.source, cf.kCFRunLoopCommonModes)
            cf.CFMachPortInvalidate(self.tap)
        self.pid = self.tap = self.source = self.callback = None
        self.controller.shortcut_reset()
