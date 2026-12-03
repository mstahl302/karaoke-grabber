"""Remember where the main window was and put it back there next time, the
way a Cocoa app's frame autosave does (product spec F13).

The window's geometry (Tk's ``"WxH+X+Y"``) is kept in settings.json. On
launch it is restored only if its title bar is on a connected display;
otherwise (the display was unplugged, or rearranged) the window opens
centred on the main display. A window partly off its display is nudged
fully onto it, and shrunk if it's bigger than the display.

Screen coordinates on macOS are relative to the main display, so a display
to its left or above it has negative x or y; nothing here clamps to 0.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import re
import sys

Rect = tuple[int, int, int, int]          # x, y, width, height in Tk coordinates (y down)

TITLE_BAR = 28            # height of the macOS title bar, in points
MIN_GRAB = 100            # how much of the title bar must be on a display to drag it

_GEOMETRY = re.compile(r"^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$")


def parse(geometry: str) -> Rect | None:
    """``"640x757+-2400+200"`` → (-2400, 200, 640, 757); None if it isn't one."""
    m = _GEOMETRY.match(geometry.strip()) if isinstance(geometry, str) else None
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))

    def coord(text: str) -> int:
        # Tk writes "+-2400" for x = -2400 and "-5" for 5 from the far edge;
        # it only ever reports the "+" form, which is what we store.
        return int(text[1:]) if text[0] == "+" else -int(text[1:])

    if w <= 1 or h <= 1:          # an unmapped window reports 1x1
        return None
    return coord(m.group(3)), coord(m.group(4)), w, h


def format_geometry(rect: Rect) -> str:
    x, y, w, h = rect
    return f"{w}x{h}+{x}+{y}"


def screens() -> list[Rect] | None:
    """The usable area (without the menu bar and Dock) of each connected
    display, in Tk coordinates, main display first; None if unknown (not
    macOS, or AppKit isn't reachable)."""
    if sys.platform != "darwin":
        return None
    try:
        frames = _nsscreen_frames()
    except Exception:
        return None
    if not frames:
        return None
    main_h = frames[0][0][3]               # Cocoa: origin bottom-left of the main display
    out = []
    for _frame, (x, y, w, h) in frames:
        out.append((round(x), round(main_h - (y + h)), round(w), round(h)))
    return out


def _nsscreen_frames() -> list[tuple[tuple[float, ...], tuple[float, ...]]]:
    """(frame, visibleFrame) of every NSScreen, via the Objective-C runtime.
    arm64 returns a CGRect (four doubles) in registers, so plain
    objc_msgSend serves for it."""
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    ctypes.cdll.LoadLibrary(ctypes.util.find_library("AppKit"))
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]

    class CGRect(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double),
                    ("w", ctypes.c_double), ("h", ctypes.c_double)]

    addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
    vp = ctypes.c_void_p
    send_id = ctypes.CFUNCTYPE(vp, vp, vp)(addr)
    send_index = ctypes.CFUNCTYPE(vp, vp, vp, ctypes.c_ulong)(addr)
    send_count = ctypes.CFUNCTYPE(ctypes.c_ulong, vp, vp)(addr)
    send_rect = ctypes.CFUNCTYPE(CGRect, vp, vp)(addr)
    sel = objc.sel_registerName

    array = send_id(objc.objc_getClass(b"NSScreen"), sel(b"screens"))
    if not array:
        return []
    result = []
    for i in range(send_count(array, sel(b"count"))):
        screen = send_index(array, sel(b"objectAtIndex:"), i)
        f = send_rect(screen, sel(b"frame"))
        v = send_rect(screen, sel(b"visibleFrame"))
        result.append(((f.x, f.y, f.w, f.h), (v.x, v.y, v.w, v.h)))
    return result


def _title_bar_on(rect: Rect, screen: Rect) -> int:
    """How many points of *rect*'s title bar are on *screen* (0 if none)."""
    x, y, w, _h = rect
    sx, sy, sw, sh = screen
    if not (sy <= y <= sy + sh - TITLE_BAR):
        return 0
    return max(0, min(x + w, sx + sw) - max(x, sx))


def _fit(rect: Rect, screen: Rect) -> Rect:
    """*rect* shrunk to fit *screen* if needed, then moved fully onto it."""
    x, y, w, h = rect
    sx, sy, sw, sh = screen
    w, h = min(w, sw), min(h, sh)
    x = min(max(x, sx), sx + sw - w)
    y = min(max(y, sy), sy + sh - h)
    return x, y, w, h


def restore(saved: str, displays: list[Rect] | None, default_size: tuple[int, int]) -> str | None:
    """The geometry to open the window with, or None to leave Tk's default.

    *saved* is the stored geometry (may be empty); *displays* comes from
    :func:`screens`. Without display information the saved geometry is used
    as it is."""
    rect = parse(saved)
    if displays is None:
        return format_geometry(rect) if rect else None
    if not displays:
        return None
    if rect is not None:
        best = max(displays, key=lambda s: _title_bar_on(rect, s))
        if _title_bar_on(rect, best) >= min(MIN_GRAB, rect[2]):
            return format_geometry(_fit(rect, best))
    # Never shown before, or its display is gone: centre it on the main display.
    w, h = (rect[2], rect[3]) if rect else default_size
    sx, sy, sw, sh = displays[0]
    w, h = min(w, sw), min(h, sh)
    return format_geometry((sx + (sw - w) // 2, sy + (sh - h) // 2, w, h))
