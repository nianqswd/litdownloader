"""Capture a window to PNG (PrintWindow + PyMuPDF), without the invisible resize borders.

Used by the screenshot tools. Note: capturing another process's Tk window this way can freeze
that window's event loop for a while; check behaviour (timers, auto-close) in runs without capture.
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from pathlib import Path


def capture_hwnd(hwnd: int, out: Path, trim_frame: bool = True) -> tuple[int, int]:
    import pymupdf

    user32, gdi32, dwm = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.dwmapi
    rect, frame = wintypes.RECT(), wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    if not trim_frame or dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) != 0:
        frame = rect  # EXTENDED_FRAME_BOUNDS unavailable (e.g. a window without a frame)
    width, height = rect.right - rect.left, rect.bottom - rect.top
    screen = user32.GetDC(0)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    gdi32.SelectObject(memory, bitmap)
    user32.PrintWindow(hwnd, memory, 2)
    header = (ctypes.c_uint32 * 10)(40, width, (-height) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(memory, bitmap, 0, height, buffer, header, 0)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory)
    user32.ReleaseDC(0, screen)
    raw = buffer.raw
    left = max(0, frame.left - rect.left)
    top = max(0, frame.top - rect.top)
    right = min(width, width - (rect.right - frame.right))
    bottom = min(height, height - (rect.bottom - frame.bottom))
    rows = []
    for y in range(top, bottom):
        line = bytearray(raw[(y * width + left) * 4:(y * width + right) * 4])
        rgb = bytearray(len(line) // 4 * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = line[2::4], line[1::4], line[0::4]  # BGRA -> RGB
        rows.append(bytes(rgb))
    out.parent.mkdir(parents=True, exist_ok=True)
    pymupdf.Pixmap(pymupdf.csRGB, right - left, bottom - top, b"".join(rows), False).save(str(out))
    return right - left, bottom - top


def on_primary_monitor(widget) -> None:
    """Move the window onto the primary monitor. On a second monitor with another scale factor the
    window is scaled by Windows and its frame bounds no longer match, so the capture comes out wrong."""
    user32 = ctypes.windll.user32
    top = widget.winfo_toplevel()
    hwnd = int(top.wm_frame(), 16)
    primary = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
    if user32.MonitorFromWindow(hwnd, 2) != primary:
        top.geometry("+60+60")
        top.update()


def capture(widget, out: Path) -> None:
    """Capture the Tk toplevel that holds `widget` (in this process)."""
    widget.update()
    on_primary_monitor(widget)
    time.sleep(0.25)
    widget.update()
    size = capture_hwnd(int(widget.winfo_toplevel().wm_frame(), 16), out)
    print("saved", out.name, *size, flush=True)
