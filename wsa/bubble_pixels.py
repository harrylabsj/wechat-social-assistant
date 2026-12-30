"""Pixel bubble rectangle & color detection from local capture screenshots.

Green bubble fill marks outgoing bubbles and light-gray fill on white chat
background marks incoming bubbles. Uses system `sips` to BMP on macOS with a
stdlib PNG fallback; results are cached on disk keyed by file size and mtime.
Never mutates databases or original images.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zlib

from .settings import secure_directory, secure_file

_TS_RE = re.compile(r"(\d{8}-\d{6})")
_DIR_INDEX: dict[str, tuple[int, dict[str, str | None]]] = {}
_MEM_CACHE: dict[str, list[dict]] = {}


def _cache_dir() -> Path | None:
    try:
        d = Path.home() / "Library/Caches/wechat-social-assistant" / "bubble-boxes-v7"
        secure_directory(d)
        return d
    except OSError:
        return None


def find_image_for_timestamp(db_path: Path | None, stamp_iso: str) -> Path | None:
    """Legacy frames only. Never guess across databases or ambiguous seconds."""
    if db_path is None:
        return None
    folder = db_path.parent / "captures"
    try:
        key = datetime.fromisoformat(stamp_iso).strftime("%Y%m%d-%H%M%S")
        if folder.is_symlink():
            return None
        changed = folder.stat().st_mtime_ns
        previous = _DIR_INDEX.get(str(folder))
        if not previous or previous[0] != changed:
            index = {}
            with os.scandir(folder) as entries:
                for entry in entries:
                    if not entry.name.startswith("frame-") or not entry.name.endswith(".png"):
                        continue
                    match = _TS_RE.search(entry.name)
                    if match and entry.is_file(follow_symlinks=False):
                        k = match.group(1)
                        index[k] = None if k in index else entry.path
            _DIR_INDEX[str(folder)] = changed, index
        hit = _DIR_INDEX[str(folder)][1].get(key)
        if hit and not Path(hit).is_symlink() and Path(hit).is_file():
            return Path(hit)
    except (ValueError, TypeError, OSError):
        pass
    return None


def has_layouts(conn):
    return bool(conn.execute("select 1 from sqlite_master where type='table' and name='capture_bubble_layouts'").fetchone())


def save_layout(conn, cid, boxes):
    """Persist geometry, direction and ink digests, never image pixels or text."""
    # [] is verified OCR-only geometry. None means decoding must be retried.
    if boxes is not None:
        conn.execute("insert or ignore into capture_bubble_layouts(capture_id, boxes) values (?,?)",
                     (cid, json.dumps(boxes, separators=(",", ":"))))


def backfill(conn, db_path):
    from . import direct
    # Only explicitly upgraded stores and approved scans call this writer.
    allowed = {cid for cid, _, _ in direct.visible(conn)}
    rows = conn.execute("""select id,captured_at,image_path from captures
        where source in ('watch','workbuddy-watch') and corrected_text is null
        and not exists(select 1 from capture_bubble_layouts where capture_id=captures.id)""")
    for cid, stamp, image_path in rows.fetchall():
        if cid in allowed:
            # Older captures stored an explicit path. Match the read path, but
            # never follow links or import an image outside this database.
            folder = db_path.resolve().parent / "captures"
            image = Path(image_path) if image_path else None
            if not (image and image.parent == folder and not folder.is_symlink()
                    and not image.is_symlink() and image.is_file() and image.suffix == ".png"):
                image = find_image_for_timestamp(db_path, stamp)
            if image:
                save_layout(conn, cid, detect_bubble_boxes(image, transient=True))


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


def _detect_pane_from_planes(W: int, H: int, planes) -> tuple[int, int, int] | None:
    """Locate (pane_left_px, header_bottom_px, input_top_px) dynamically from RGB planes."""
    if W < 360 or H < 300:
        return None

    def gray(x: int, y: int) -> int:
        rp, gp, bp = planes[y]
        return (rp[x] * 77 + gp[x] * 150 + bp[x] * 29) >> 8

    from .windows_capture import _chat_pane_gray, _detect_input_top_exact
    pane = _chat_pane_gray(W, H, gray)
    if not pane:
        return None
    left, _, _, header = pane
    bottom = _detect_input_top_exact(W, H, gray, left, header)
    return (left, header, bottom) if bottom is not None else None


def detect_bubble_boxes(
    png_path: Path | str,
    *,
    transient=False,
    crop=None,
    pane_left: float | None = None,
) -> list[dict] | None:
    p = Path(png_path)
    try:
        st = p.stat()
    except OSError:
        return None if transient else []
    pane_key = "" if pane_left is None else f":{pane_left:.4f}"
    key = hashlib.sha256(f"7:{p.resolve()}:{st.st_size}:{st.st_mtime_ns}{pane_key}".encode()).hexdigest()[:24]
    if not transient and key in _MEM_CACHE:
        return _MEM_CACHE[key]
    cdir = None if transient else _cache_dir()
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
        return None if transient else []
    else:
        boxes = _detect_from_planes(*info, cropped=crop is not None, pane_left=pane_left)
        if crop is not None:
            # recognize_crop maps OCR back to the original window coordinates.
            left, scale = crop
            for b in boxes:
                for k in ("x0", "x1"):
                    b[k] = left + b[k] * (1 - left)
                for k in ("y0", "y1"):
                    b[k] = .115 + b[k] * scale
    if transient:
        return boxes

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


def _detect_from_planes(
    W: int,
    H: int,
    planes,
    *,
    cropped=False,
    pane_left: float | None = None,
) -> list[dict]:
    if cropped:
        pane_x = 0
        gy0, gy1 = 0, H
    else:
        detected = _detect_pane_from_planes(W, H, planes)
        if detected is None:
            # Geometry only for images without window chrome. This never
            # selects text for OCR or changes the retained screenshot.
            pane_x = int(round((pane_left or 0) * W))
            gy0, gy1 = 0, H
        else:
            pane_x, gy0, gy1 = detected
            if pane_left is not None and 0.0 <= pane_left <= 0.85:
                pane_x = max(pane_x, int(round(pane_left * W)))
    pane_w = max(1, W - pane_x)
    gx0 = pane_x + int(.035 * pane_w)
    gx1 = pane_x + int(.97 * pane_w)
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
    # A non-reversible mask digest distinguishes OCR drift from actual edits.
    # Use dark strokes rather than the fill (text selection changes its tint).
    # Require both a dark red channel and a low green level. This retains
    # stroke cores under selection tint without encoding the background.
    dark_red = bytes(int(value < 28) for value in range(256))
    dark_green = bytes(int(value < 80) for value in range(256))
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
            if (xr - xl) < max(12, .018 * pane_w) or (yb - yt) < .014 * H:
                continue
            if (xr - xl) > .88 * pane_w or (yb - yt) > .85 * H:
                continue
            vx0, vx1 = xl / W, xr / W
            vy0, vy1 = 1 - yb / H, 1 - yt / H
            rel_x0 = (xl - pane_x) / pane_w
            if target == 2 and rel_x0 > .45:
                continue
            box = dict(x0=round(vx0, 4), x1=round(vx1, 4),
                       y0=round(vy0, 4), y1=round(vy1, 4), side=side)
            # A scroll moves the same glyphs along Y. Hash only the ink
            # rows, ignoring blank padding introduced by the 4px sampling grid.
            digest = hashlib.sha256(struct.pack(">II", xl, xr))
            first_ink = None
            count = 0
            for offset, row in enumerate(planes[yt:yb]):
                red = int.from_bytes(row[0][xl:xr].translate(dark_red), "little")
                green = int.from_bytes(row[1][xl:xr].translate(dark_green), "little")
                core = red & green
                count += core.bit_count()
                if core:
                    if first_ink is None:
                        first_ink = offset
                    digest.update(struct.pack(">I", offset - first_ink))
                    digest.update(core.to_bytes(xr - xl, "little"))
            if count >= 64:
                box["ink"] = digest.hexdigest()
            out.append(box)
    out.sort(key=lambda b: -b["y1"])
    return out
