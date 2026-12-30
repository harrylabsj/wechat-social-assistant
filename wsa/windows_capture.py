"""Native Windows foreground WeChat detection, window capture, and pane-gated OCR.

Uses only Python standard library (ctypes + Win32 API + zlib/struct PNG codec)
and Windows' built-in WinRT Windows.Media.Ocr engine via ``wsa.windows_ocr``.
Zero third-party Python dependencies and zero network calls.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
from pathlib import Path
import platform
import struct
import tempfile
import zlib

from .observations import OCRObservation
from .settings import secure_directory, secure_file

WECHAT_PROCESS_NAMES = frozenset({"wechat.exe", "weixin.exe"})
LOCK_PROCESS_NAMES = frozenset({"lockapp.exe", "logonui.exe"})

SPI_GETSCREENSAVERRUNNING = 0x0072
DESKTOP_SWITCHDESKTOP = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0


# ---------------------------------------------------------------------------
# Pure-Python PNG codec, cropping, resizing, and WeChat chat-pane detector
# ---------------------------------------------------------------------------

def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def encode_png_rgba(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    if width <= 0 or height <= 0 or len(rgba) != width * height * 4:
        raise ValueError("invalid RGBA buffer dimensions")
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        start = y * stride
        raw.extend(rgba[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + _png_chunk(b"IEND", b"")
    )


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgba(data: bytes) -> tuple[int, int, bytearray]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG image")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", payload)
        elif tag == b"IDAT":
            idat.extend(payload)
        elif tag == b"IEND":
            break
    if not width or not height or bit_depth != 8 or interlace != 0:
        raise ValueError("unsupported PNG format (requires non-interlaced 8-bit PNG)")
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise ValueError(f"unsupported PNG color type: {color_type}")
    bpp = channels
    stride = width * bpp
    raw = zlib.decompress(bytes(idat))
    expected = height * (stride + 1)
    if len(raw) < expected:
        raise ValueError("truncated PNG image data")
    prev = bytearray(stride)
    out = bytearray(width * height * 4)
    rpos = 0
    for y in range(height):
        ftype = raw[rpos]
        rpos += 1
        row = bytearray(raw[rpos : rpos + stride])
        rpos += stride
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, b, c)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"unsupported PNG filter type: {ftype}")
        prev = row
        dst_base = y * width * 4
        if color_type == 6:
            out[dst_base : dst_base + width * 4] = row
        elif color_type == 2:
            for x in range(width):
                si = x * 3
                di = dst_base + x * 4
                out[di] = row[si]
                out[di + 1] = row[si + 1]
                out[di + 2] = row[si + 2]
                out[di + 3] = 255
        elif color_type == 0:
            for x in range(width):
                v = row[x]
                di = dst_base + x * 4
                out[di] = out[di + 1] = out[di + 2] = v
                out[di + 3] = 255
        elif color_type == 4:
            for x in range(width):
                si = x * 2
                v = row[si]
                di = dst_base + x * 4
                out[di] = out[di + 1] = out[di + 2] = v
                out[di + 3] = row[si + 1]
    return width, height, out


def png_image_size(path: Path | str) -> tuple[int, int]:
    with Path(path).open("rb") as fh:
        header = fh.read(24)
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise ValueError("unsupported image header (expected PNG)")
    width, height = struct.unpack(">II", header[16:24])
    return int(width), int(height)


def crop_rgba(
    width: int, height: int, rgba: bytes | bytearray, x: int, y: int, crop_w: int, crop_h: int
) -> tuple[int, int, bytearray]:
    if x < 0 or y < 0 or crop_w <= 0 or crop_h <= 0 or x + crop_w > width or y + crop_h > height:
        raise ValueError("crop region is outside the image bounds")
    out = bytearray(crop_w * crop_h * 4)
    src_stride = width * 4
    dst_stride = crop_w * 4
    for row in range(crop_h):
        src_start = (y + row) * src_stride + x * 4
        dst_start = row * dst_stride
        out[dst_start : dst_start + dst_stride] = rgba[src_start : src_start + dst_stride]
    return crop_w, crop_h, out


def crop_png_file(path: Path | str, x: int, y: int, crop_w: int, crop_h: int) -> Path:
    target = Path(path)
    width, height, rgba = decode_png_rgba(target.read_bytes())
    cw, ch, cropped = crop_rgba(width, height, rgba, x, y, crop_w, crop_h)
    png_bytes = encode_png_rgba(cw, ch, cropped)
    tmp = target.with_name(f".{target.stem}.crop.tmp")
    tmp.write_bytes(png_bytes)
    try:
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return secure_file(target)


def pad_and_zoom_rgba(
    width: int, height: int, rgba: bytes | bytearray, *, padding_ratio: float = 0.0, zoom: int = 1
) -> tuple[int, int, bytearray, int]:
    """Place cropped header at top of a white canvas and optionally 2x scale for OCR."""
    canvas_h = max(height, int(math.ceil(width * padding_ratio)))
    out_w = width * zoom
    out_h = canvas_h * zoom
    canvas = bytearray([255] * (out_w * out_h * 4))
    if zoom == 1:
        row_bytes = width * 4
        for row in range(height):
            start = row * row_bytes
            canvas[start : start + row_bytes] = rgba[start : start + row_bytes]
    else:
        for row in range(height):
            src_row = row * width * 4
            for zy in range(zoom):
                dst_row = (row * zoom + zy) * out_w * 4
                for col in range(width):
                    si = src_row + col * 4
                    px = rgba[si : si + 4]
                    di = dst_row + col * zoom * 4
                    for zx in range(zoom):
                        canvas[di + zx * 4 : di + (zx + 1) * 4] = px
    return out_w, out_h, canvas, canvas_h


def _detect_header_bottom(width: int, height: int, gray, left: int) -> int:
    pane_w = width - left
    if pane_w < 200:
        return 0
    x_step = max(1, pane_w // 300)
    xs = list(range(left + 8, width - max(8, width // 50), x_step))
    if not xs:
        return 0
    minimum = len(xs) * 3 // 4
    header = 0
    for y in range(max(24, height // 50), min(height // 4, 220)):
        if abs(gray(left + 3, y) - gray(left + 3, y - 1)) < 4:
            continue
        hits = 0
        for x in xs:
            if abs(gray(x, y) - gray(x, y - 1)) >= 4:
                hits += 1
        if hits >= minimum:
            if header != 0 and y - header > 5:
                break
            header = y
    return header


def _detect_input_top_exact(width: int, height: int, gray, left: int, header: int) -> int | None:
    pane_w = width - left
    if pane_w < 200:
        return None
    x_step = max(1, pane_w // 300)
    xs = list(range(left + 8, width - max(8, width // 50), x_step))
    if not xs:
        return None
    minimum = len(xs) * 4 // 5
    # A rounded composer has an inset top rule and two persistent side
    # borders below it. An inset message separator alone is insufficient.
    inset = min(64, pane_w // 6)

    def side_border(edge, direction, y):
        for offset in range(2, inset):
            x = edge + direction * offset
            if all(abs(gray(x, y + dy) - gray(x - direction, y + dy)) >= 4
                   for dy in (12, 24, 36)):
                return True
        return False

    lo, hi = header + 41, height - 20
    for y in range(lo, hi):
        if any(abs(gray(x, y) - gray(x, y - 1)) < 4 for x in (left + inset, width - 1 - inset)):
            continue
        row_grays = [gray(x, y) for x in xs]
        hits = sum(1 for x, g in zip(xs, row_grays) if abs(g - gray(x, y - 1)) >= 4)
        if hits >= minimum:
            # Verify the candidate line itself is horizontally uniform (a real UI divider, not content).
            med = sorted(row_grays)[len(row_grays) // 2]
            uniform = sum(1 for g in row_grays if abs(g - med) <= 6)
            if uniform < minimum:
                continue
            flush = all(abs(gray(x, y) - gray(x, y - 1)) >= 4 for x in (left + 3, width - 4))
            if not flush and not (y + 36 < height and side_border(left, 1, y)
                                  and side_border(width - 1, -1, y)):
                continue
            return y  # Never extend into a draft to reach a later separator.
    return None


def detect_chat_pane(width: int, height: int, rgba: bytes | bytearray) -> tuple[int, int, int, int] | None:
    """Locate the right chat header rect (x, 0, w-x, header_h), independent of left/right pane ratio."""
    if width < 360 or height < 300:
        return None

    def gray(x: int, y: int) -> int:
        idx = (y * width + x) * 4
        return (rgba[idx] * 77 + rgba[idx + 1] * 150 + rgba[idx + 2] * 29) >> 8

    return _chat_pane_gray(width, height, gray)


def _chat_pane_gray(width, height, gray):
    y_step = max(1, height // 240)
    ys = list(range(height // 50, height - height // 50, y_step))
    if not ys:
        return None
    required = len(ys) * 3 // 4
    min_chat_w = max(220, width // 5)
    scan_start = max(16, width // 50)
    scan_end = width - min_chat_w
    clusters: list[list[int]] = []
    if scan_start < scan_end:
        for x in range(scan_start, scan_end):
            hits = 0
            for y in ys:
                if abs(gray(x, y) - gray(x - 1, y)) >= 2:
                    hits += 1
            if hits >= required:
                if clusters and x - clusters[-1][1] <= 8:
                    clusters[-1][1] = x
                else:
                    clusters.append([x, x])

    if len(clusters) == 1:
        left = clusters[0][1] + 1
    elif len(clusters) == 2:
        # Support WeChat's 3-column layout (narrow nav rail + session list + chat pane)
        # regardless of sidebar width ratio, while rejecting unrelated multi-column windows.
        nav_limit = max(180, width * 22 // 100)
        if (clusters[0][1] > nav_limit
                or clusters[1][0] - clusters[0][1] < 60
                or width - (clusters[1][1] + 1) < min_chat_w):
            return None
        left = clusters[1][1] + 1
    elif not clusters:
        # Standalone popped-out WeChat chat window: require both real header and input dividers.
        header = _detect_header_bottom(width, height, gray, 0)
        if header <= 0 or _detect_input_top_exact(width, height, gray, 0, header) is None:
            return None
        return 0, 0, width, header
    else:
        return None

    header = _detect_header_bottom(width, height, gray, left)
    if header <= 0:
        return None
    return left, 0, width - left, header


def detect_input_top(width: int, height: int, rgba: bytes | bytearray, left: int, header: int) -> int | None:
    """Locate the horizontal divider above WeChat's input box, excluding unsent drafts."""
    if width < 360 or height < 300:
        return None

    def gray(x: int, y: int) -> int:
        idx = (y * width + x) * 4
        return (rgba[idx] * 77 + rgba[idx + 1] * 150 + rgba[idx + 2] * 29) >> 8

    return _detect_input_top_exact(width, height, gray, left, header)


# ---------------------------------------------------------------------------
# Win32 foreground window detection & targeted window screenshot
# ---------------------------------------------------------------------------

class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def _win32_apis():
    if platform.system() != "Windows":
        from .ocr import CaptureError
        raise CaptureError("Windows capture requires Windows.", stage="window_lookup", code="unsupported_platform")
    return ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.kernel32


def _is_screen_locked() -> bool:
    if platform.system() != "Windows":
        return False
    user32 = ctypes.windll.user32
    running = ctypes.c_int(0)
    if user32.SystemParametersInfoW(SPI_GETSCREENSAVERRUNNING, 0, ctypes.byref(running), 0) and running.value:
        return True
    hdesk = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
    if not hdesk:
        return True
    user32.CloseDesktop(hdesk)
    return False


def _process_name_for_hwnd(hwnd: int) -> str | None:
    if not hwnd:
        return None
    user32, _, kernel32 = _win32_apis()
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return None
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
    finally:
        kernel32.CloseHandle(handle)
    return None


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    user32, _, _ = _win32_apis()
    rect = _RECT()
    try:
        dwmapi = ctypes.windll.dwmapi
        hr = dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            ctypes.c_uint(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
            return int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)
    except (AttributeError, OSError):
        pass
    if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return int(rect.left), int(rect.top), int(rect.right - rect.left), int(rect.bottom - rect.top)
    return None


def _matches_allowed_app(proc_name: str | None, allowed_apps: tuple[str, ...] = ()) -> bool:
    if not proc_name:
        return False
    low = proc_name.strip().lower()
    is_wechat = low in WECHAT_PROCESS_NAMES
    if not allowed_apps:
        return is_wechat
    for name in allowed_apps:
        n = name.strip()
        if n in ("微信", "WeChat", "Weixin"):
            if is_wechat:
                return True
        elif low in (n.lower(), f"{n.lower()}.exe"):
            return True
    return False


def frontmost_app_status():
    from .ocr import FrontmostAppStatus

    if platform.system() != "Windows":
        return FrontmostAppStatus(name=None, method="win32", detail="not Windows")
    if _is_screen_locked():
        return FrontmostAppStatus(name="screensaver", method="win32", detail="locked")
    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return FrontmostAppStatus(name=None, method="win32", detail="no foreground window")
    proc = _process_name_for_hwnd(hwnd)
    if not proc:
        return FrontmostAppStatus(name=None, method="win32", detail="process unavailable")
    low = proc.lower()
    if low in LOCK_PROCESS_NAMES:
        return FrontmostAppStatus(name="screensaver", method="win32", detail="locked")
    if low in WECHAT_PROCESS_NAMES:
        return FrontmostAppStatus(name="WeChat", method="win32", detail="ok")
    return FrontmostAppStatus(name=Path(proc).stem, method="win32", detail="ok")


def frontmost_window_id(allowed_apps: tuple[str, ...] = ()) -> int:
    from .ocr import NoVisibleWindowError, WindowSwitchedError

    user32, _, _ = _win32_apis()
    if _is_screen_locked():
        raise NoVisibleWindowError("Windows session is locked", stage="window_lookup")
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        raise NoVisibleWindowError("frontmost application has no visible window", stage="window_lookup")
    proc = _process_name_for_hwnd(hwnd)
    if not _matches_allowed_app(proc, allowed_apps):
        raise WindowSwitchedError("请切换到微信聊天窗口，再开始采集。", stage="window_lookup")
    if not user32.IsWindowVisible(wintypes.HWND(hwnd)) or user32.IsIconic(wintypes.HWND(hwnd)):
        raise NoVisibleWindowError("frontmost application has no visible window", stage="window_lookup")
    rect = _window_rect(hwnd)
    if not rect or rect[2] <= 10 or rect[3] <= 10:
        raise NoVisibleWindowError("frontmost application has no visible window", stage="window_lookup")
    return hwnd


def _bgra_to_rgba(bgra: bytes | bytearray, width: int, height: int) -> bytearray:
    out = bytearray(len(bgra))
    for i in range(0, width * height * 4, 4):
        out[i] = bgra[i + 2]
        out[i + 1] = bgra[i + 1]
        out[i + 2] = bgra[i]
        out[i + 3] = 255
    return out


def _is_blank_bgra(bgra: bytes | bytearray) -> bool:
    step = max(4, (len(bgra) // 4000) * 4)
    for i in range(0, len(bgra), step):
        if bgra[i] or bgra[i + 1] or bgra[i + 2]:
            return False
    return True


def capture_window_png(output_path: Path | str, window_id: int) -> Path:
    """Capture only the target Win32 window to a PNG file (PrintWindow with BitBlt fallback)."""
    from .ocr import CaptureError, NoVisibleWindowError

    user32, gdi32, _ = _win32_apis()
    hwnd = wintypes.HWND(int(window_id))
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        raise NoVisibleWindowError("target window is no longer visible", stage="capture")
    rect = _window_rect(int(window_id))
    if not rect or rect[2] <= 10 or rect[3] <= 10:
        raise NoVisibleWindowError("target window has empty bounds", stage="capture")
    left, top, width, height = rect

    src_dc = user32.GetWindowDC(hwnd)
    if not src_dc:
        raise CaptureError("GetWindowDC failed", stage="capture", code="gdi_dc_failed")
    mem_dc = gdi32.CreateCompatibleDC(src_dc)
    bmp = gdi32.CreateCompatibleBitmap(src_dc, width, height)
    old_obj = None
    try:
        if not mem_dc or not bmp:
            raise CaptureError("GDI bitmap allocation failed", stage="capture", code="gdi_alloc_failed")
        old_obj = gdi32.SelectObject(mem_dc, bmp)
        printed = bool(user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT))
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = width
        bmi.biHeight = -height  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        got = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS) if printed else 0
        if not got or _is_blank_bgra(buf.raw):
            screen_dc = user32.GetDC(None)
            if not screen_dc:
                raise CaptureError("GetDC(screen) failed", stage="capture", code="gdi_screen_dc_failed")
            try:
                if not gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, SRCCOPY):
                    raise CaptureError("BitBlt window capture failed", stage="capture", code="gdi_bitblt_failed")
            finally:
                user32.ReleaseDC(None, screen_dc)
            got = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
            if not got:
                raise CaptureError("GetDIBits failed", stage="capture", code="gdi_dib_failed")
        rgba = _bgra_to_rgba(buf.raw, width, height)
    finally:
        if old_obj and mem_dc:
            gdi32.SelectObject(mem_dc, old_obj)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, src_dc)

    path = Path(output_path)
    secure_directory(path.parent)
    path.write_bytes(encode_png_rgba(width, height, rgba))
    return secure_file(path)


def capture_screen_png(output_path: Path | str) -> Path:
    from .ocr import CaptureError

    user32, gdi32, _ = _win32_apis()
    width = int(user32.GetSystemMetrics(0))
    height = int(user32.GetSystemMetrics(1))
    if width <= 0 or height <= 0:
        raise CaptureError("unable to determine screen dimensions", stage="capture", code="screen_size_failed")
    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bmp = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old_obj = None
    try:
        if not screen_dc or not mem_dc or not bmp:
            raise CaptureError("GDI screen bitmap allocation failed", stage="capture", code="gdi_alloc_failed")
        old_obj = gdi32.SelectObject(mem_dc, bmp)
        if not gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, 0, 0, SRCCOPY):
            raise CaptureError("BitBlt screen capture failed", stage="capture", code="gdi_bitblt_failed")
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = width
        bmi.biHeight = -height
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS):
            raise CaptureError("GetDIBits failed", stage="capture", code="gdi_dib_failed")
        rgba = _bgra_to_rgba(buf.raw, width, height)
    finally:
        if old_obj and mem_dc:
            gdi32.SelectObject(mem_dc, old_obj)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if screen_dc:
            user32.ReleaseDC(None, screen_dc)

    path = Path(output_path)
    secure_directory(path.parent)
    path.write_bytes(encode_png_rgba(width, height, rgba))
    return secure_file(path)


# ---------------------------------------------------------------------------
# Windows pane-gated direct_ocr (1:1 parity with macos_ocr.swift + ocr.py)
# ---------------------------------------------------------------------------

def direct_ocr_windows(image_path: Path | str, *, retain: bool = False, on_skip=None, crop_only: bool = False):
    """Inspect WeChat right pane header first, then crop/OCR right pane body on Windows."""
    from .direct import body_looks_like_group, resolve_header, search_anchor
    from .ocr import CaptureError, OCRText
    from . import windows_ocr

    path = Path(image_path)
    try:
        width, height, rgba = decode_png_rgba(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise CaptureError(f"无法读取窗口截图：{exc}", stage="ocr", code="invalid_image") from exc

    pane = detect_chat_pane(width, height, rgba)
    if not pane:
        if on_skip:
            on_skip("missing_divider")
        return None

    pane_x, _, pane_w, header_h = pane
    _, _, header_rgba = crop_rgba(width, height, rgba, pane_x, 0, pane_w, header_h)

    with tempfile.TemporaryDirectory(prefix="wsa-win-ocr-") as folder:
        tmp_dir = Path(folder)
        top_rows: list[OCRObservation] = []
        title_passes: set[str] = set()

        def run_header_passes(specs: list[tuple[float, float, str, int]]) -> None:
            prepared: list[tuple[str, int, int, Path]] = []
            batch_paths: dict[str, Path] = {}
            for fraction, padding, label, zoom in specs:
                roi_w = int(math.floor(pane_w * fraction))
                if roi_w <= 4 or header_h <= 4:
                    continue
                rw, rh, roi_rgba = crop_rgba(pane_w, header_h, header_rgba, 0, 0, roi_w, header_h)
                cw, ch, padded_rgba, logical_canvas_h = pad_and_zoom_rgba(rw, rh, roi_rgba, padding_ratio=padding, zoom=zoom)
                part_path = tmp_dir / f"hdr-{label}.png"
                part_path.write_bytes(encode_png_rgba(cw, ch, padded_rgba))
                prepared.append((label, roi_w, logical_canvas_h, part_path))
                batch_paths[label] = part_path
            if not prepared:
                return
            batch_obs = windows_ocr.ocr_batch_observations(batch_paths)
            for label, roi_w, logical_canvas_h, _ in prepared:
                obs = batch_obs.get(label, ())
                src_tag = f"right-{label}@{pane_x / width}"
                for r in obs:
                    if not r.bbox or not r.text.strip():
                        continue
                    bx = (pane_x + r.bbox_x * roi_w) / width
                    by = 1.0 - (1.0 - r.bbox_y) * logical_canvas_h / height
                    bw = r.bbox_width * roi_w / width
                    bh = r.bbox_height * logical_canvas_h / height
                    title_margin = min(pane_w * 0.25, max(header_h * 2.2, 60.0))
                    if r.bbox_x * roi_w < title_margin:
                        title_passes.add(label)
                    top_rows.append(
                        OCRObservation(
                            text=r.text,
                            confidence=r.confidence,
                            bbox_x=bx,
                            bbox_y=by,
                            bbox_width=bw,
                            bbox_height=bh,
                            source=src_tag,
                            sequence=len(top_rows),
                        )
                    )

        run_header_passes([
            (1.0, 0.25, "wide", 1),
            (0.89, 0.12, "title", 1),
            (0.51, 0.30, "focus", 1),
            (0.27, 0.40, "zoom", 2),
        ])
        if len(title_passes) < 2 or title_passes.isdisjoint({"wide", "title"}):
            run_header_passes([
                (1.0, 0.0, "strip", 1),
                (1.0, 0.32, "widezoom", 2),
                (0.42, 0.38, "close", 1),
            ])

        title, reason = resolve_header(top_rows)
        if not title:
            if on_skip:
                on_skip(reason)
            return None

        panel = title.source == "vision-right-validated"
        x_norm = float(top_rows[0].source.split("@")[1]) if panel else max(0.0, title.bbox_x - 0.004)
        body_left = max(pane_x, int(math.floor(width * x_norm)))
        body_w = width - body_left
        body_bottom = detect_input_top(width, height, rgba, pane_x, header_h)
        if body_bottom is None:
            if on_skip:
                on_skip("missing_divider")
            return None
        body_h = body_bottom - header_h
        if body_w <= 4 or body_h <= 4:
            if on_skip:
                on_skip("empty_body")
            return None

        bw, bh, body_rgba = crop_rgba(width, height, rgba, body_left, header_h, body_w, body_h)
        body_png = encode_png_rgba(bw, bh, body_rgba)
        search = next((r for r in top_rows if search_anchor(r)), None)

        if crop_only or retain:
            tmp_out = path.with_name(f".{path.stem}.win-crop.tmp")
            tmp_out.write_bytes(body_png)
            try:
                os.replace(tmp_out, path)
            finally:
                tmp_out.unlink(missing_ok=True)
            secure_file(path)
            if crop_only:
                if abs(bw - width * (1.0 - x_norm)) > 2 or not 0.35 <= bh / height <= 0.87:
                    raise CaptureError("私聊截图裁剪尺寸异常", stage="ocr", code="crop_mismatch")
                return title, search, x_norm, bh / height

        from . import emoji_vision
        detected_emojis, masked_body_rgba = emoji_vision.detect_and_mask_emojis(
            bw, bh, body_rgba, crop_x=body_left, crop_y=header_h, full_width=width, full_height=height
        )
        body_ocr_path = tmp_dir / "body-ocr.png"
        body_ocr_path.write_bytes(encode_png_rgba(bw, bh, masked_body_rgba) if detected_emojis else body_png)
        raw_body = windows_ocr.ocr_image_observations(body_ocr_path)
        visible = []
        for idx, r in enumerate(raw_body):
            if not r.bbox or not r.text.strip():
                continue
            mapped_x = (body_left + r.bbox_x * bw) / width
            mapped_y = (height - body_bottom + r.bbox_y * bh) / height
            mapped_w = r.bbox_width * bw / width
            mapped_h = r.bbox_height * bh / height
            if mapped_x >= x_norm - 0.001 and 0.115 <= mapped_y < (1.0 if panel else 0.94):
                visible.append(
                    OCRObservation(
                        text=r.text,
                        confidence=r.confidence,
                        bbox_x=mapped_x,
                        bbox_y=mapped_y,
                        bbox_width=mapped_w,
                        bbox_height=mapped_h,
                        source="vision-right-body" if panel else r.source,
                        sequence=idx,
                    )
                )
        if detected_emojis:
            visible = list(
                emoji_vision.merge_emojis_into_observations(
                    visible, detected_emojis, source="vision-right-body" if panel else "windows-ocr"
                )
            )
        from .ocr import _chat_text_rows
        visible = _chat_text_rows(visible, x_norm, width, height, header_h, rgba=rgba)
        if not visible:
            if on_skip:
                on_skip("empty_body")
            return None
        if body_looks_like_group(title.text, visible, pane_left=x_norm):
            if on_skip:
                on_skip("group")
            return None
        rows = ((search,) if search else ()) + (title,) + tuple(visible)
        return OCRText("\n".join(r.text for r in rows), rows)


def ocr_group_window_windows(image_path: Path | str) -> tuple[str, float, tuple[OCRObservation, ...]] | None:
    """Extract (group_name, pane_left, body_observations) from a Windows WeChat group-chat screenshot."""
    from . import emoji_vision, group_friends, windows_ocr

    path = Path(image_path)
    try:
        width, height, rgba = decode_png_rgba(path.read_bytes())
    except (OSError, ValueError):
        return None
    pane = detect_chat_pane(width, height, rgba)
    if not pane:
        return None
    pane_x, _, pane_w, header_h = pane
    _, _, header_rgba = crop_rgba(width, height, rgba, pane_x, 0, pane_w, header_h)

    with tempfile.TemporaryDirectory(prefix="wsa-win-grp-") as folder:
        tmp_dir = Path(folder)
        rw, rh, roi_rgba = crop_rgba(pane_w, header_h, header_rgba, 0, 0, pane_w, header_h)
        cw, ch, padded_rgba, logical_canvas_h = pad_and_zoom_rgba(rw, rh, roi_rgba, padding_ratio=0.25, zoom=1)
        hdr_path = tmp_dir / "hdr-wide.png"
        hdr_path.write_bytes(encode_png_rgba(cw, ch, padded_rgba))
        obs = windows_ocr.ocr_image_observations(hdr_path)
        pane_left = pane_x / width
        src_tag = f"right-wide@{pane_left}"
        top_rows = [
            OCRObservation(
                text=r.text,
                confidence=r.confidence,
                bbox_x=(pane_x + r.bbox_x * pane_w) / width,
                bbox_y=1.0 - (1.0 - r.bbox_y) * logical_canvas_h / height,
                bbox_width=r.bbox_width * pane_w / width,
                bbox_height=r.bbox_height * logical_canvas_h / height,
                source=src_tag,
                sequence=idx,
            )
            for idx, r in enumerate(obs)
            if r.bbox and r.text.strip()
        ]
        group_name = group_friends.extract_group_name(top_rows)
        if not group_name:
            return None

        body_bottom = detect_input_top(width, height, rgba, pane_x, header_h)
        if body_bottom is None:
            return None
        body_h = body_bottom - header_h
        if pane_w <= 4 or body_h <= 4:
            return None
        bw, bh, body_rgba = crop_rgba(width, height, rgba, pane_x, header_h, pane_w, body_h)
        detected_emojis, masked_body_rgba = emoji_vision.detect_and_mask_emojis(
            bw, bh, body_rgba, crop_x=pane_x, crop_y=header_h, full_width=width, full_height=height
        )
        body_ocr_path = tmp_dir / "body-ocr.png"
        body_ocr_path.write_bytes(encode_png_rgba(bw, bh, masked_body_rgba) if detected_emojis else encode_png_rgba(bw, bh, body_rgba))
        raw_body = windows_ocr.ocr_image_observations(body_ocr_path)
        visible = []
        for idx, r in enumerate(raw_body):
            if not r.bbox or not r.text.strip():
                continue
            mapped_x = (pane_x + r.bbox_x * bw) / width
            mapped_y = (height - body_bottom + r.bbox_y * bh) / height
            mapped_w = r.bbox_width * bw / width
            mapped_h = r.bbox_height * bh / height
            if mapped_x >= pane_left - 0.001 and 0.115 <= mapped_y < 1.0:
                visible.append(
                    OCRObservation(
                        text=r.text,
                        confidence=r.confidence,
                        bbox_x=mapped_x,
                        bbox_y=mapped_y,
                        bbox_width=mapped_w,
                        bbox_height=mapped_h,
                        source="vision-right-body",
                        sequence=idx,
                    )
                )
        visible_tuple = tuple(visible)
        if detected_emojis:
            visible_tuple = emoji_vision.merge_emojis_into_observations(
                visible_tuple, detected_emojis, source="vision-right-body"
            )
        if not visible_tuple:
            return None
        return group_name, pane_left, visible_tuple
