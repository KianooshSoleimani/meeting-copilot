"""Floating see-through window for the overlay page (macOS, via pywebview).

Run by `meeting-copilot --glass`, or by hand:
    python -m meeting_copilot.glass http://127.0.0.1:8765/?overlay=1
Frameless, always on top, transparent: whatever is behind it stays visible.
Drag it by its top strip, resize from the edges.
"""

from __future__ import annotations

import sys

import webview

WIDTH, HEIGHT = 440, 620


class Api:
    def close(self) -> None:
        """The ✕ button. pywebview's destroy() leaves this frameless window on screen, so end
        the process: that removes the window, and the app that started it stops too."""
        import os
        import threading

        threading.Timer(0.15, os._exit, [0]).start()

    def drag(self) -> None:
        """Called on mouse-down in the top strip: the window follows the pointer until the
        button is released. Uses macOS's own pointer position, which is correct on every
        display (pywebview's built-in drag region moves the window off screen with two)."""
        from PyObjCTools import AppHelper

        AppHelper.callAfter(_follow_pointer)


def _follow_pointer() -> None:
    import AppKit
    from PyObjCTools import AppHelper

    win = webview.windows[0].native
    start = AppKit.NSEvent.mouseLocation()
    origin = win.frame().origin
    dx, dy = origin.x - start.x, origin.y - start.y

    def step() -> None:
        if not AppKit.NSEvent.pressedMouseButtons() & 1:
            return
        m = AppKit.NSEvent.mouseLocation()
        win.setFrameOrigin_(AppKit.NSPoint(m.x + dx, m.y + dy))
        AppHelper.callLater(1 / 120, step)

    step()


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765/?overlay=1"
    screen = webview.screens[0]
    webview.create_window(
        "Meeting Copilot", url, js_api=Api(),
        width=WIDTH, height=HEIGHT, x=max(0, screen.width - WIDTH - 24), y=60,
        min_size=(300, 220), resizable=True, frameless=True, easy_drag=False,
        transparent=True, on_top=True, text_select=True,
    )
    webview.start()


if __name__ == "__main__":
    main()
