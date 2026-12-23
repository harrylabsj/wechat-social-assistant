"""Pixel bubble rectangle & color detection from local capture screenshots.

Green bubble fill marks outgoing bubbles and light-gray fill on white chat
background marks incoming bubbles. Uses system `sips` to BMP on macOS with a
stdlib PNG fallback; results are cached on disk keyed by file size and mtime.
Never mutates databases or original images.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import pwd
import re
import shutil
import struct
import subprocess
import tempfile
import zlib

from .settings import secure_directory, secure_file

_TS_RE = re.compile(r"(\d{8}-\d{6})")
_DIR_INDEX: dict[str, dict[str, str]] = {}
_MEM_CACHE: dict[str, list[dict]] = {}


def _real_home() -> Path:
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, OSError):
        return Path.home()


def _cache_dir() -> Path | None:
    try:
        d = _real_home() / "Library/Caches/wechat-social-assistant" / "bubble-boxes-v1"
        secure_directory(d)
        return d
    except OSError:
        return None


def _capture_dirs(db_path: Path | None = None) -> list[Path]:
    dirs: list[Path] = []
    if db_path is not None and db_path.parent.name.startswith("data"):
        dirs.append(db_path.parent / "captures")
    home = _real_home()
    base = home / "Library/Application Support/wechat-social-assistant"
    dirs.extend([base / "data-v18/captures", base / "data/captures"])
    out: list[Path] = []
    for d in dirs:
        try:
            if d.is_dir() and not d.is_symlink() and d not in out:
                out.append(d)
        except OSError:
            continue
    return out


def find_image_for_timestamp(db_path: Path | None, stamp_iso: str) -> Path | None:
    try:
        key = datetime.fromisoformat(stamp_iso).strftime("%Y%m%d-%H%M%S")
    except (ValueError, TypeError):
        return None
    for d in _capture_dirs(db_path):
        key_d = str(d)
        if key_d not in _DIR_INDEX:
            idx: dict[str, str] = {}
            try:
                for entry in os.scandir(d):
                    if not entry.name.endswith(".png"):
                        continue
                    m = _TS_RE.search(entry.name)
                    if m:
                        idx.setdefault(m.group(1), entry.path)
            except OSError:
                pass
            _DIR_INDEX[key_d] = idx
        hit = _DIR_INDEX[key_d].get(key)
        if hit and Path(hit).is_file():
            return Path(hit)
    return None


def _bmp_planes(png_path: Path):
    sips = shutil.which("sips")
    if not sips:
        return None
    with tempfile.TemporaryDirectory(prefix="wsa-bpx-") as td:
        bmp = Path(td) / "i.bmp"
        subprocess.run([sips, "-s", "format", "bmp", str(png_path), "--out", str(bmp)],
                       capture_output=True, timeout=20, check=True)
        data = bmp.read_bytes()
    off = struct.unpack_from("<I", data, 10)[0]
    W = struct.unpack_from("<i", data, 18)[0]
    H = struct.unpack_from("<i", data, 22)[0]
    bpp = struct.unpack_from("<H", data, 28)[0]
    comp = struct.unpack_from("<I", data, 30)[0]
    if comp not in (0, 3) or bpp not in (24, 32) or W <= 0 or H == 0:
        return None
    step = bpp // 8
    stride = ((W * bpp + 31) // 32) * 4
    if comp == 3:
        rmask, gmask, bmask = struct.unpack_from("<III", data, 54)
    else:
        rmask, gmask, bmask = 0xFF0000, 0xFF00, 0xFF
    def bidx(mask: int, default_byte: int) -> int:
        return (((mask & -mask).bit_length() - 1) // 8) if mask else default_byte
    ri, gi, bi = bidx(rmask, 2), bidx(gmask, 1), bidx(bmask, 0)
    top_down = H < 0
    H = abs(H)
    planes = []
    for y_top in range(H):
        src_y = y_top if top_down else (H - 1 - y_top)
        base = off + src_y * stride
        seg = data[base:base + W * step]
        planes.append((seg[ri::step][:W], seg[gi::step][:W], seg[bi::step][:W]))
    return W, H, planes


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _png_planes(png_path: Path):
    raw = png_path.read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    W = H = bit_depth = color_type = interlace = 0
    idat = bytearray()
    plte = b""
    while pos + 8 <= len(raw):
        length = struct.unpack_from(">I", raw, pos)[0]
        ctype = raw[pos + 4:pos + 8]
        body = raw[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            W, H, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif ctype == b"PLTE":
            plte = body
        elif ctype == b"IDAT":
            idat.extend(body)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 3, 6) or W <= 0 or H <= 0:
        return None
    bpp = {0: 1, 2: 3, 3: 1, 6: 4}[color_type]
    stride = W * bpp
    decomp = zlib.decompress(bytes(idat))
    prev = bytearray(stride)
    planes = []
    p = 0
    for _ in range(H):
        ftype = decomp[p]; p += 1
        row = bytearray(decomp[p:p + stride]); p += stride
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                c = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(a, prev[i], c)) & 0xFF
        prev = row
        rb = bytes(row)
        if color_type in (2, 6):
            planes.append((rb[0::bpp][:W], rb[1::bpp][:W], rb[2::bpp][:W]))
        elif color_type == 0:
            planes.append((rb[:W], rb[:W], rb[:W]))
        else:
            rp = bytearray(W); gp = bytearray(W); bp = bytearray(W)
            for x in range(W):
                idx = rb[x] * 3
                rp[x] = plte[idx]; gp[x] = plte[idx + 1]; bp[x] = plte[idx + 2]
            planes.append((bytes(rp), bytes(gp), bytes(bp)))
    return W, H, planes


def detect_bubble_boxes(png_path: Path | str) -> list[dict]:
    p = Path(png_path)
    try:
        st = p.stat()
    except OSError:
        return []
    key = hashlib.sha256(f"{p.resolve()}:{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:24]
    if key in _MEM_CACHE:
        return _MEM_CACHE[key]
    cdir = _cache_dir()
    cfile = cdir / f"{key}.json" if cdir else None
    if cfile is not None and cfile.is_file():
        try:
            cached = json.loads(cfile.read_text(encoding="utf-8"))
            if isinstance(cached, list):
                _MEM_CACHE[key] = cached
                return cached
        except (OSError, ValueError):
            pass

    try:
        info = _bmp_planes(p) or _png_planes(p)
    except (OSError, ValueError, struct.error, zlib.error, subprocess.SubprocessError):
        info = None
    if info is None:
        boxes: list[dict] = []
    else:
        boxes = _detect_from_planes(info[0], info[1], info[2])

    if cdir is not None and cfile is not None:
        try:
            tmp = cdir / f".{key}.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(boxes, ensure_ascii=False), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, cfile)
        except OSError:
            pass
    _MEM_CACHE[key] = boxes
    return boxes


def _detect_from_planes(W: int, H: int, planes) -> list[dict]:
    gx0, gx1 = int(.30 * W), int(.97 * W)
    gy0, gy1 = int(.09 * H), int(.77 * H)
    xs = list(range(gx0, gx1, 4))
    ys = list(range(gy0, gy1, 4))
    nx = len(xs)
    ny = len(ys)
    if nx < 2 or ny < 2:
        return []
    grid = bytearray(nx * ny)
    for r, y_px in enumerate(ys):
        rp, gp, bp = planes[y_px]
        row_base = r * nx
        for c, x_px in enumerate(xs):
            rr = rp[x_px]; g = gp[x_px]; b = bp[x_px]
            if g > rr + 35 and g > b + 35 and g > 170:
                grid[row_base + c] = 1
            elif (224 <= rr <= 246 and 224 <= g <= 246 and 224 <= b <= 248
                  and abs(rr - g) <= 4 and abs(b - g) <= 6):
                grid[row_base + c] = 2

    out: list[dict] = []
    for target, side in ((1, "outgoing"), (2, "incoming")):
        visited = bytearray(nx * ny)
        for idx in range(nx * ny):
            if grid[idx] != target or visited[idx]:
                continue
            q = [idx]
            visited[idx] = 1
            cells = []
            while q:
                cur = q.pop()
                cells.append(cur)
                r = cur // nx
                c = cur - r * nx
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
                    r2 = r + dr
                    c2 = c + dc
                    if 0 <= r2 < ny and 0 <= c2 < nx:
                        ni = r2 * nx + c2
                        if not visited[ni] and grid[ni] == target:
                            visited[ni] = 1
                            q.append(ni)
            if len(cells) < 45:
                continue
            rmin = ny; rmax = 0; cmin = nx; cmax = 0
            for cell in cells:
                r = cell // nx
                c = cell - r * nx
                if r < rmin: rmin = r
                if r > rmax: rmax = r
                if c < cmin: cmin = c
                if c > cmax: cmax = c
            xl = gx0 + cmin * 4
            xr = gx0 + (cmax + 1) * 4
            yt = gy0 + rmin * 4
            yb = gy0 + (rmax + 1) * 4
            if (xr - xl) < .045 * W or (yb - yt) < .014 * H:
                continue
            if (xr - xl) > .80 * W or (yb - yt) > .85 * H:
                continue
            vx0, vx1 = xl / W, xr / W
            vy0, vy1 = 1 - yb / H, 1 - yt / H
            if target == 2 and vx0 > .45:
                continue
            out.append(dict(x0=round(vx0, 4), x1=round(vx1, 4), y0=round(vy0, 4), y1=round(vy1, 4), side=side))
    out.sort(key=lambda b: -b["y1"])
    return out
